"""模板定位与工作表结构解析。

模板名形如 ``2.2 Harmonic Current Test_100%-50%-25%.xlsx``：下划线前是报告标题
前缀，下划线后是这份模板覆盖的负载组合。程序据此挑选模板，不再让用户填"负载
数量"。

模板只负责"骨架"（哪些行是哪个样本、哪个电压、哪个负载），数据由 report 填。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from openpyxl.formatting.formatting import ConditionalFormattingList
from openpyxl.styles import Border, PatternFill, Side

from .config import (
    FIRST_SECTION_ROW,
    LOAD_HEADER_ROW,
    READING_COLUMN_OFFSET,
    ROWS_PER_SECTION,
    TABLE_FIRST_COLUMN,
    TEMPLATE_GLOB,
    TEMPLATE_NAME_MARK,
    VOLTAGE_COLUMN,
    VOLTAGE_ROW_STEP,
    resource_dir,
    template_dir,
)


@dataclass(frozen=True)
class TemplateInfo:
    """一份模板：路径、标题前缀、负载组合。"""

    path: Path
    prefix: str  # "2.2 Harmonic Current Test_"
    label: str  # "100%-50%-25%"
    loads: tuple[str, ...]  # ("100", "50", "25")

    @property
    def name(self) -> str:
        return self.path.name


def load_key(text: str) -> str | None:
    """从 "100%" / "75W" / "input 75w" 里取出负载数字。"""
    numbers = re.findall(r"\d+", text)
    return numbers[0] if numbers else None


def parse_template_name(path: Path) -> TemplateInfo | None:
    """解析模板文件名；不合命名规则返回 None。

    合进 EMI_deal 后 template/ 里还躺着 2.1 Conducted EMI Measurement_*.xlsx，
    所以只认文件名里带 "Harmonic" 的那些，免得分不清两套模板。
    """
    stem = path.stem
    if TEMPLATE_NAME_MARK.lower() not in stem.lower():
        return None
    if "_" not in stem:
        return None
    prefix, _, combination = stem.rpartition("_")
    tokens = [token for token in combination.split("-") if token]
    loads = tuple(filter(None, (load_key(token) for token in tokens)))
    if not prefix or not loads:
        return None
    return TemplateInfo(path=path, prefix=f"{prefix}_", label=combination, loads=loads)


def list_templates() -> list[TemplateInfo]:
    """列出模板目录里所有能解析的模板。"""
    folder = template_dir()
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob(TEMPLATE_GLOB)):
        info = parse_template_name(path)
        if info is not None:
            found.append(info)
    return found


def find_template(
    loads: Iterable[str] | None = None, explicit: str | Path | None = None
) -> TemplateInfo | None:
    """按负载组合挑模板；explicit 给了就直接用那个文件。

    匹配要求负载集合完全一致（100%-50%-25% 不会去配 100%-50%-20%-10%）。
    """
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file() and not path.is_absolute():
            # 相对路径：先按当前目录找，找不到再按程序目录（界面上"相对"模式）
            candidate = resource_dir() / path
            if candidate.is_file():
                path = candidate
        if not path.is_file():
            return None
        info = parse_template_name(path)
        if info is not None:
            return info
        return TemplateInfo(
            path=path, prefix=f"{path.stem}_", label=path.stem, loads=()
        )

    wanted = tuple(sorted(set(loads or ())))
    if not wanted:
        return None
    for info in list_templates():
        if tuple(sorted(set(info.loads))) == wanted:
            return info
    return None


def describe_templates() -> str:
    """把现有模板的负载组合列成人话，用于报错提示。"""
    labels = [info.label for info in list_templates()]
    return "、".join(labels) if labels else "（模板目录为空）"


def load_columns(worksheet) -> dict[str, int]:
    """从表头行解析 负载量 -> 限值列，例如 {'100': 8, '75': 11}。

    不写死列位置：模板有多少个负载列都能自适配。
    """
    columns: dict[str, int] = {}
    for column in range(1, worksheet.max_column + 1):
        value = worksheet.cell(LOAD_HEADER_ROW, column).value
        if value is None:
            continue
        text = str(value)
        lowered = text.lower()
        has_number = re.search(r"\d", text) is not None
        looks_like_load = "load" in lowered or "%" in text or "w" in lowered
        if not (has_number and looks_like_load):
            continue
        key = re.findall(r"\d+", text)[0]
        columns.setdefault(key, column)  # 重复表头保留第一个
    return columns


def section_rows(worksheet) -> list[int]:
    """模板里可用的样本分区起始行。"""
    rows = []
    for row in range(FIRST_SECTION_ROW, worksheet.max_row + 1, ROWS_PER_SECTION):
        if worksheet.cell(row, VOLTAGE_COLUMN).value is not None:
            rows.append(row)
    return rows


def find_header_column(
    worksheet, text: str, header_row: int = LOAD_HEADER_ROW
) -> int | None:
    """在表头行里按文字找列号。

    负载列有几组会改变后面列的绝对位置（4 组负载时 Comments 从 R 列挪到 U 列），
    所以 Work Order / Comments 这类列不能用写死的列号。
    """
    wanted = text.lower()
    for row in (header_row, header_row - 1, header_row + 1):
        for column in range(1, worksheet.max_column + 1):
            value = worksheet.cell(row, column).value
            if isinstance(value, str) and wanted in value.lower():
                return column
    return None


def find_section_row(worksheet, label: float | str) -> int | None:
    """在 B 列里找小节号（1 / 3.1 / 5.2 ...）所在的行。"""
    for row in range(1, worksheet.max_row + 1):
        value = worksheet.cell(row, 2).value
        if value is None:
            continue
        if value == label:
            return row
        if isinstance(value, str) and isinstance(label, str) and value.strip() == label:
            return row
        if (
            isinstance(value, (int, float))
            and isinstance(label, (int, float))
            and abs(float(value) - float(label)) < 1e-9
        ):
            return row
    return None


def find_voltage_row(worksheet, section_row: int, voltage: int) -> int | None:
    for row in range(section_row, section_row + ROWS_PER_SECTION, VOLTAGE_ROW_STEP):
        value = worksheet.cell(row, VOLTAGE_COLUMN).value
        if value is None:
            continue
        try:
            if int(value) == voltage:
                return row
        except (TypeError, ValueError):
            # 单元格里是文字（换模板时可能出现）就跳过，不该因此崩掉整轮
            continue
    return None


def clear_section(worksheet, section_row: int, load_columns: Sequence[int]) -> None:
    """清空未使用的分区。

    模板的空分区里预置了 230 V / 谐波 3 次和 Pass 判定公式，样本不足时这些
    占位值会留在报告里，看起来像"测过且合格"。谐波次数（G）和判定（Q）的
    公式链要保留，否则后面分区的引用会断。
    """
    for row in range(section_row, section_row + ROWS_PER_SECTION):
        columns = [VOLTAGE_COLUMN, VOLTAGE_COLUMN + 1]
        for column in load_columns:
            columns.append(column)  # 限值列
            columns.append(column + READING_COLUMN_OFFSET)  # 读数列
        for column in columns:
            try:
                worksheet.cell(row, column).value = None
            except AttributeError:
                # 合并区域内的从属单元格是只读的，跳过
                continue


def _clamp_range(ref: str, last_row: int) -> str:
    """把条件格式范围收窄到 last_row 以内。"""
    if ":" not in ref:
        return ref
    head, tail = ref.split(":", 1)
    letters = "".join(ch for ch in tail if ch.isalpha())
    digits = "".join(ch for ch in tail if ch.isdigit())
    if not digits:
        return ref
    if int(digits) <= last_row:
        return ref
    return f"{head}:{letters}{last_row}"


def _shrink_conditional_formatting(worksheet, last_row: int) -> None:
    """条件格式（Q45:Q234）指向已删掉的区域会让 Excel 报错，收窄到表尾。"""
    entries = [
        (str(item.sqref), list(item.rules)) for item in worksheet.conditional_formatting
    ]
    worksheet.conditional_formatting = ConditionalFormattingList()
    for ref, rules in entries:
        clamped = _clamp_range(ref, last_row)
        for rule in rules:
            worksheet.conditional_formatting.add(clamped, rule)


def _medium_side(worksheet, row: int, column: int) -> Side | None:
    """找一条模板自带的 medium 边框当样板，画的框才和模板同色同粗细。"""
    border = worksheet.cell(row, column).border
    for side in (border.left, border.right, border.top, border.bottom):
        if side is not None and side.style == "medium":
            return side
    for other in range(TABLE_FIRST_COLUMN, worksheet.max_column + 1):
        border = worksheet.cell(row, other).border
        for side in (border.left, border.right, border.top, border.bottom):
            if side is not None and side.style == "medium":
                return side
    return None


def _set_edge(cell, edge: str, side: Side) -> None:
    """只换某一边的边框，其余三边保持模板原样。"""
    border = cell.border
    parts = {
        "left": border.left,
        "right": border.right,
        "top": border.top,
        "bottom": border.bottom,
    }
    parts[edge] = side
    try:
        cell.border = Border(**parts)
    except AttributeError:
        # 合并区域里的从属单元格是只读的，跳过
        return


WHITE_FILL = PatternFill(fill_type="solid", fgColor="FFFFFFFF")


def _white_margin(
    worksheet, first_row: int, last_row: int, first_col: int, last_col: int
) -> None:
    """把框外紧挨着的那一格刷成白底，粗框线才干净利落。"""
    targets = []
    for column in range(first_col, last_col + 1):
        targets.append((first_row - 1, column))
        targets.append((last_row + 1, column))
    for row in range(first_row, last_row + 1):
        targets.append((row, first_col - 1))
        targets.append((row, last_col + 1))
    for row, column in targets:
        if not (1 <= row <= worksheet.max_row and 1 <= column <= worksheet.max_column):
            continue  # 越界会凭空多出一行/列，把 dimension 撑大
        try:
            worksheet.cell(row, column).fill = WHITE_FILL
        except AttributeError:
            continue


def outline_block(
    worksheet,
    first_row: int,
    last_row: int,
    first_col: int,
    last_col: int,
    white_margin: bool = True,
) -> None:
    """给一块矩形套一圈粗框线，框外紧挨着的一格刷白底。

    必须放在删行之后调用：``delete_rows`` 会把模板原有的边框一起带走，先画的白画。

    模板自己的 5.2 表格只有左右两边是 medium，上边是 thin、底边在删分区时丢了，
    所以这里四边统一按模板已有的 medium 线重画，线色也照着模板取。
    """
    if first_row > last_row or first_col > last_col:
        return
    side = _medium_side(worksheet, first_row, first_col) or Side(style="medium")
    for column in range(first_col, last_col + 1):
        _set_edge(worksheet.cell(first_row, column), "top", side)
        _set_edge(worksheet.cell(last_row, column), "bottom", side)
    for row in range(first_row, last_row + 1):
        _set_edge(worksheet.cell(row, first_col), "left", side)
        _set_edge(worksheet.cell(row, last_col), "right", side)
    if white_margin:
        _white_margin(worksheet, first_row, last_row, first_col, last_col)


def styled_last_column(worksheet, row: int) -> int:
    """某一行里最右一个带边框的列号（描述区 B8:P8 的右边界就靠它）。"""
    last = TABLE_FIRST_COLUMN
    for column in range(TABLE_FIRST_COLUMN, worksheet.max_column + 1):
        border = worksheet.cell(row, column).border
        if any(
            side is not None and side.style
            for side in (border.left, border.right, border.top, border.bottom)
        ):
            last = column
    return last


def table_bounds(worksheet, sections: Sequence[int]) -> tuple[int, int]:
    """表格 (末行, 右边界列号)，都按模板自身的框线判断。

    右边界不是 Comments 列：2 负载模板画到 P，3 负载到 S，4 负载到 V，
    按 Comments 倒推会少画或画错列。
    """
    if not sections:
        return worksheet.max_row, worksheet.max_column
    last_row = sections[-1] + ROWS_PER_SECTION - 1
    # 模板在表格下面还留了一行空行，末行要用算出来的，不能用 max_row
    last_row = min(last_row, worksheet.max_row)
    return last_row, styled_last_column(worksheet, last_row)


def find_description_row(worksheet) -> int | None:
    """找「1 Test Description」那一行（B 列是 1、C 列写着 Test Description）。"""
    for row in range(1, min(worksheet.max_row, 60) + 1):
        label = worksheet.cell(row, 3).value
        if not isinstance(label, str) or "description" not in label.lower():
            continue
        number = worksheet.cell(row, 2).value
        if number is None:
            continue
        text = str(number).strip()
        if text in ("1", "1.0"):
            return row
    return None


def trim_unused_sections(worksheet, sections: Sequence[int], used: int) -> int:
    """只保留前 used 个样本分区，把后面的行整段删掉。

    模板按 5 组样本准备，实际一般只有 3 组；留着空分区会多出一大截空白表格。
    框线由 :func:`outline_block` 在本函数之后补，删行会把原来的边框一起带走。
    返回表格最后一行。
    """
    if used <= 0 or used >= len(sections):
        return sections[-1] if sections else 0

    keep_last = sections[used] - 1
    count = worksheet.max_row - sections[used] + 1
    if count > 0:
        worksheet.delete_rows(sections[used], count)

    # openpyxl 的 delete_rows 不会清理跨到删除区里的合并单元格；残留会让保存后的
    # max_row 反弹回去，必须自己摘掉。
    for mcr in [
        m for m in list(worksheet.merged_cells.ranges) if m.max_row > keep_last
    ]:
        worksheet.merged_cells.ranges.remove(mcr)

    # 行格式（高度、行号索引）也留在 row_dimensions 里，保存时会写成空 <row>，
    # 把 dimension 又撑回去，一并清掉。
    for row in [
        key for key in list(worksheet.row_dimensions.keys()) if key > keep_last
    ]:
        del worksheet.row_dimensions[row]

    _shrink_conditional_formatting(worksheet, keep_last)
    return keep_last
