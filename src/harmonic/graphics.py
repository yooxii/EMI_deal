"""把模板里的图片/文本框搬回成品，并按需要插入现场照片。

openpyxl 读取再保存 xlsx 时会把 drawing 部件（图片、文本框、形状）整个丢掉，
所以这里在 wb.save() 之后直接对成品包做一次"嫁接"：

1. 从模板包里取出 xl/drawings/*、xl/media/*，原样写进成品包；
2. 给工作表的 sheet xml 补 <drawing r:id>、给工作表 rels 补关系、给
   [Content_Types].xml 补图片类型和 drawing 部件类型；
3. 如果给了照片，就把模板 5.1 小节那张示例照片去掉，换成照片（宽 8 cm，
   太高就等比缩小，保证不越过 5.2 小节）。
"""

from __future__ import annotations

import os
import re
import struct
import tempfile
import zipfile
from pathlib import Path
from typing import Mapping

EMU_PER_CM = 360_000
EMU_PER_PT = 12_700

REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
DRAWING_REL_TYPE = f"{R_NS}/drawing"
IMAGE_REL_TYPE = f"{R_NS}/image"
DRAWING_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.drawing+xml"

IMAGE_CONTENT_TYPES = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "gif": "image/gif",
    "bmp": "image/bmp",
}


class GraphicsError(RuntimeError):
    """嫁接图片失败（文件缺失、包结构不认识等）。"""


# ---------------------------------------------------------------- 图片尺寸
def _jpeg_pixel_size(data: bytes) -> tuple[int, int]:
    index = 2
    limit = len(data)
    while index + 9 < limit:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        segment_length = int.from_bytes(data[index + 2 : index + 4], "big")
        if marker in (
            0xC0,
            0xC1,
            0xC2,
            0xC3,
            0xC5,
            0xC6,
            0xC7,
            0xC9,
            0xCA,
            0xCB,
            0xCD,
            0xCE,
            0xCF,
        ):
            height = int.from_bytes(data[index + 5 : index + 7], "big")
            width = int.from_bytes(data[index + 7 : index + 9], "big")
            return width, height
        index += 2 + segment_length
    raise GraphicsError("JPEG 里找不到 SOF 段，无法读取尺寸")


def image_pixel_size(path: Path) -> tuple[int, int]:
    """读图片像素尺寸，只依赖标准库（PNG / JPEG / GIF / BMP）。"""
    data = path.read_bytes()
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        width, height = struct.unpack(">II", data[16:24])
        return width, height
    if data[:2] == b"\xff\xd8":
        return _jpeg_pixel_size(data)
    if data[:6] in (b"GIF87a", b"GIF89a"):
        width, height = struct.unpack("<HH", data[6:10])
        return width, height
    if data[:2] == b"BM":
        width, height = struct.unpack("<ii", data[18:26])
        return abs(width), abs(height)
    raise GraphicsError(f"无法识别的图片格式（支持 png/jpeg/gif/bmp）：{path.name}")


# ---------------------------------------------------------------- 尺寸规划
def photo_size(
    pixel_width: int, pixel_height: int, max_width_emu: int, available_height_emu: int
) -> tuple[int, int]:
    """按固定宽度算高度；高度超出可用空间就整体等比缩小。"""
    if pixel_width <= 0 or pixel_height <= 0:
        raise GraphicsError("图片尺寸为 0，无法插入")
    width = max_width_emu
    height = int(round(width * pixel_height / pixel_width))
    if available_height_emu > 0 and height > available_height_emu:
        scale = available_height_emu / height
        width = int(round(width * scale))
        height = available_height_emu
    return width, height


def available_height_emu(
    row_heights_pt: Mapping[int, float],
    start_row: int,
    start_offset_emu: int,
    last_row: int,
) -> int:
    """从某行内的纵向偏移算到 last_row 末尾，还剩多少高度。"""
    total = -start_offset_emu
    for row in range(start_row, last_row + 1):
        total += int(round(float(row_heights_pt.get(row, 15.0)) * EMU_PER_PT))
    return max(total, 0)


# ---------------------------------------------------------------- 锚点
_ANCHOR_FROM = re.compile(
    r"<xdr:from>\s*<xdr:col>(\d+)</xdr:col>\s*<xdr:colOff>(\d+)</xdr:colOff>\s*"
    r"<xdr:row>(\d+)</xdr:row>\s*<xdr:rowOff>(\d+)</xdr:rowOff>",
    re.S,
)
_TWO_CELL = re.compile(r"<xdr:twoCellAnchor[^>]*>.*?</xdr:twoCellAnchor>", re.S)


def _find_photo_anchor(drawing_xml: str) -> tuple[tuple[int, int, int, int], str]:
    """定位模板 5.1 小节那张示例照片：返回 (锚点, 完整块)。

    锚点是 0 基行列；5.1 的相框在第 26 行附近，logo 在第 0 行，据此区分。
    """
    for block in _TWO_CELL.findall(drawing_xml):
        if "<xdr:pic>" not in block:
            continue
        match = _ANCHOR_FROM.search(block)
        if not match:
            continue
        anchor = tuple(int(value) for value in match.groups())
        if anchor[2] >= 20:
            return anchor, block
    return (1, 129540, 26, 57150), ""


def _pic_xml(shape_id: int, name: str, rel_id: str, cx: int, cy: int) -> str:
    return (
        f'<xdr:pic><xdr:nvPicPr><xdr:cNvPr id="{shape_id}" name="{name}"/>'
        '<xdr:cNvPicPr><a:picLocks noChangeAspect="1"/></xdr:cNvPicPr>'
        "</xdr:nvPicPr><xdr:blipFill>"
        f'<a:blip xmlns:r="{R_NS}" r:embed="{rel_id}"/>'
        "<a:stretch><a:fillRect/></a:stretch></xdr:blipFill><xdr:spPr>"
        f'<a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        "</xdr:spPr></xdr:pic>"
    )


def _photo_anchor_xml(
    anchor: tuple[int, int, int, int], rel_id: str, cx: int, cy: int
) -> str:
    col, col_off, row, row_off = anchor
    return (
        "<xdr:oneCellAnchor>"
        f"<xdr:from><xdr:col>{col}</xdr:col><xdr:colOff>{col_off}</xdr:colOff>"
        f"<xdr:row>{row}</xdr:row><xdr:rowOff>{row_off}</xdr:rowOff></xdr:from>"
        f'<xdr:ext cx="{cx}" cy="{cy}"/>'
        + _pic_xml(9001, "Photo", rel_id, cx, cy)
        + "<xdr:clientData/></xdr:oneCellAnchor>"
    )


# ---------------------------------------------------------------- 包操作
def _drawing_parts(names: list[str]) -> tuple[str | None, str | None]:
    drawing = next(
        (
            n
            for n in names
            if n.startswith("xl/drawings/drawing") and n.endswith(".xml")
        ),
        None,
    )
    if drawing is None:
        return None, None
    rels = drawing.replace("/drawings/", "/drawings/_rels/") + ".rels"
    return drawing, (rels if rels in names else None)


def _next_rel_id(rels_xml: str) -> str:
    used = {int(value) for value in re.findall(r'Id="rId(\d+)"', rels_xml)}
    index = 1
    while index in used:
        index += 1
    return f"rId{index}"


def _patch_content_types(xml: str, extensions: set[str], drawing_part: str) -> str:
    defaults = []
    for extension in sorted(extensions):
        content_type = IMAGE_CONTENT_TYPES.get(extension)
        if not content_type or re.search(rf'Extension="{extension}"', xml, re.I):
            continue
        defaults.append(
            f'<Default Extension="{extension}" ContentType="{content_type}"/>'
        )
    if defaults:
        opening = re.search(r"<Types\b[^>]*>", xml)
        if opening:
            xml = xml[: opening.end()] + "".join(defaults) + xml[opening.end() :]
    if drawing_part and f'PartName="/{drawing_part}"' not in xml:
        xml = xml.replace(
            "</Types>",
            f'<Override PartName="/{drawing_part}" '
            f'ContentType="{DRAWING_CONTENT_TYPE}"/></Types>',
        )
    return xml


def _patch_sheet(xml: str, rel_id: str) -> str:
    # openpyxl 装了 Pillow 时会自己写一个 <drawing>；先摘掉，只保留注入的这个，
    # 否则工作表里出现两个 <drawing>，Excel 直接打不开。
    xml = re.sub(r"<drawing\b[^>]*/>", "", xml)
    root_tag_end = xml.index(">")
    if "xmlns:r=" not in xml[:root_tag_end]:
        xml = xml[:root_tag_end] + f' xmlns:r="{R_NS}"' + xml[root_tag_end:]
    element = f'<drawing r:id="{rel_id}"/>'
    for marker in ("<legacyDrawing", "<tableParts", "<extLst", "</worksheet>"):
        position = xml.find(marker)
        if position != -1:
            return xml[:position] + element + xml[position:]
    return xml + element


def _sheet_part(names: list[str]) -> str:
    candidates = sorted(
        name for name in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)
    )
    if not candidates:
        raise GraphicsError("成品包里找不到工作表部件")
    return candidates[0]


def inject_graphics(
    template_path: Path,
    output_path: Path,
    *,
    photo: Path | None = None,
    row_heights_pt: Mapping[int, float] | None = None,
    last_row: int = 41,
    max_width_emu: int = 8 * EMU_PER_CM,
) -> None:
    """把模板的图片/文本框注入成品包；给了 photo 就替换 5.1 的示例照片。"""
    with zipfile.ZipFile(template_path) as template_zip:
        names = template_zip.namelist()
        drawing_part, drawing_rels_part = _drawing_parts(names)
        if drawing_part is None:
            if photo is None:
                return
            raise GraphicsError("模板里没有 drawing 部件，无法定位 5.1 的照片占位")

        drawing_xml = template_zip.read(drawing_part).decode("utf-8")
        rels_xml = (
            template_zip.read(drawing_rels_part).decode("utf-8")
            if drawing_rels_part
            else (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<Relationships xmlns="{REL_NS}"></Relationships>'
            )
        )
        media = {
            name: template_zip.read(name)
            for name in names
            if name.startswith("xl/media/")
        }

    anchor, block = _find_photo_anchor(drawing_xml)
    extra_media: dict[str, bytes] = {}
    extensions: set[str] = set()

    if photo is not None:
        pixel_width, pixel_height = image_pixel_size(photo)
        available = available_height_emu(
            row_heights_pt or {},
            start_row=anchor[2] + 1,
            start_offset_emu=anchor[3],
            last_row=last_row,
        )
        cx, cy = photo_size(pixel_width, pixel_height, max_width_emu, available)

        if block:
            drawing_xml = drawing_xml.replace(block, "")
            old_rel = re.search(r'r:embed="(rId\d+)"', block)
            if old_rel:
                rels_xml = re.sub(
                    rf'<Relationship Id="{old_rel.group(1)}"[^>]*/>', "", rels_xml
                )

        rel_id = _next_rel_id(rels_xml)
        extension = photo.suffix.lower().lstrip(".") or "png"
        extensions.add(extension)
        media_name = f"image{len(media) + 1}.{extension}"
        extra_media[f"xl/media/{media_name}"] = photo.read_bytes()
        rels_xml = rels_xml.replace(
            "</Relationships>",
            f'<Relationship Id="{rel_id}" Type="{IMAGE_REL_TYPE}" '
            f'Target="../media/{media_name}"/></Relationships>',
        )
        drawing_xml = drawing_xml.replace(
            "</xdr:wsDr>", _photo_anchor_xml(anchor, rel_id, cx, cy) + "</xdr:wsDr>"
        )

    referenced = set(re.findall(r'Target="\.\./media/([^"]+)"', rels_xml))
    media = {
        name: data for name, data in media.items() if name.split("/")[-1] in referenced
    }
    media.update(extra_media)
    extensions |= {name.rsplit(".", 1)[-1].lower() for name in media}
    if not media:
        return

    with zipfile.ZipFile(output_path) as output_zip:
        out_names = output_zip.namelist()
        sheet_part = _sheet_part(out_names)
        sheet_rels_part = (
            sheet_part.replace("worksheets/", "worksheets/_rels/") + ".rels"
        )
        sheet_xml = output_zip.read(sheet_part).decode("utf-8")
        content_types = output_zip.read("[Content_Types].xml").decode("utf-8")
        existing = {name: output_zip.read(name) for name in out_names}

    drawing_name = drawing_part.split("/")[-1]
    drawing_rels_target = (
        drawing_part.replace("/drawings/", "/drawings/_rels/") + ".rels"
    )
    sheet_rels = existing.get(sheet_rels_part)
    if sheet_rels is None:
        sheet_rel_id = "rId1"
        sheet_rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{REL_NS}">'
            f'<Relationship Id="{sheet_rel_id}" Type="{DRAWING_REL_TYPE}" '
            f'Target="../drawings/{drawing_name}"/></Relationships>'
        )
    else:
        sheet_rels_xml = sheet_rels.decode("utf-8")
        match = re.search(
            rf'Id="(rId\d+)"[^>]*Target="\.\./drawings/{re.escape(drawing_name)}"',
            sheet_rels_xml,
        )
        if match:
            sheet_rel_id = match.group(1)
        else:
            sheet_rel_id = _next_rel_id(sheet_rels_xml)
            sheet_rels_xml = sheet_rels_xml.replace(
                "</Relationships>",
                f'<Relationship Id="{sheet_rel_id}" Type="{DRAWING_REL_TYPE}" '
                f'Target="../drawings/{drawing_name}"/></Relationships>',
            )

    sheet_xml = _patch_sheet(sheet_xml, sheet_rel_id)
    content_types = _patch_content_types(content_types, extensions, drawing_part)

    handle, temporary = tempfile.mkstemp(suffix=".xlsx", dir=str(output_path.parent))
    os.close(handle)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as target:
            for name, payload in existing.items():
                if name in media or name in (drawing_part, drawing_rels_part):
                    continue
                if name == sheet_part:
                    payload = sheet_xml.encode("utf-8")
                elif name == "[Content_Types].xml":
                    payload = content_types.encode("utf-8")
                elif name == sheet_rels_part:
                    payload = sheet_rels_xml.encode("utf-8")
                target.writestr(name, payload)
            if sheet_rels_part not in existing:
                target.writestr(sheet_rels_part, sheet_rels_xml.encode("utf-8"))
            target.writestr(drawing_part, drawing_xml.encode("utf-8"))
            target.writestr(drawing_rels_target, rels_xml.encode("utf-8"))
            for name, payload in media.items():
                target.writestr(name, payload)
    except Exception:
        Path(temporary).unlink(missing_ok=True)
        raise

    Path(temporary).replace(output_path)
