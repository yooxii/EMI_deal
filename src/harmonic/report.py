"""把测量数据写进模板、保存报告并打包原始 txt。

这里是唯一的"写表格"入口：build_report() 串起 定位模板 → 解析数据 → 写分区 →
清理空分区 → 填工令/附件名 → 打包 → 保存 → 嫁接图片，业务错误统一用
ReportResult(ok=False) 表达。
"""

from __future__ import annotations

import logging
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable

import openpyxl as xl
from openpyxl.styles import Alignment
from openpyxl.utils import get_column_letter

from .config import (
    FALLBACK_NAME_PREFIX,
    FIRST_HARMONIC,
    FIRST_SECTION_ROW,
    HARMONIC_STEP,
    MODEL_CELL,
    PHOTO_LAST_ROW,
    PHOTO_WIDTH_CM,
    READING_COLUMN_OFFSET,
    ROWS_PER_VOLTAGE,
    SECTION_DETAILS_LABEL,
    SERIAL_COLUMN,
    START_DATE_CELL,
    TABLE_FIRST_COLUMN,
    TABLE_TOP_ROW,
    UNIT_SCALE,
    VALUE_DECIMALS,
)
from .datasource import collect_measurements, parse_voltage_load
from .graphics import GraphicsError, inject_graphics
from .log import LOGGER_NAME, warn
from .ole import OleError, embed_file, excel_available
from .template import (
    TemplateInfo,
    describe_templates,
    find_description_row,
    find_header_column,
    find_section_row,
    find_template,
    find_voltage_row,
    load_columns,
    outline_block,
    section_rows,
    styled_last_column,
    table_bounds,
    trim_unused_sections,
)

_CENTER = Alignment(horizontal="center", vertical="center")  # 复用，避免逐格新建


@dataclass
class ReportResult:
    """一次生成任务的结果；失败时 ok=False，message 直接可展示给用户。"""

    ok: bool
    message: str
    workbook_path: Path | None = None
    zip_path: Path | None = None
    samples: int = 0
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- 模板选择
def detect_loads(directory: Path) -> list[str]:
    """扫一遍样本目录，收集文件名里出现过的负载（如 ['100', '50', '25']）。"""
    loads: set[str] = set()
    for folder in sorted(p for p in directory.iterdir() if p.is_dir()):
        for txt in folder.glob("*.txt"):
            resolved = parse_voltage_load(txt.name)
            if resolved is not None:
                loads.add(str(resolved[1]))
    return sorted(loads, key=lambda value: int(value))


def resolve_template(
    directory: str | Path, template: str | Path | None = None
) -> TemplateInfo | None:
    """按数据目录里的负载组合挑模板（模板名里写着全部负载）。"""
    directory = Path(directory).expanduser()
    if not directory.is_dir():
        return None
    return find_template(detect_loads(directory), template)


def default_output_name(
    directory: str | Path,
    template: TemplateInfo | None = None,
    start_date: str | date | None = None,
) -> str:
    """报告默认文件名：模板标题前缀 + 机种 + 开始日期的月份。

    月份取界面上选的「开始日期」，没填才用今天。
    例：``2.2 Harmonic Current Test_FSM038-GQ1G_11月.xlsx``
    """
    model = Path(directory).expanduser().name
    prefix = template.prefix if template is not None else FALLBACK_NAME_PREFIX
    when = parse_start_date(start_date) or date.today()
    return f"{prefix}{model}_{when.month}月.xlsx"


# ---------------------------------------------------------------- 写表格
def to_milli_ampere(text: str) -> float | None:
    try:
        return round(float(text) * UNIT_SCALE, VALUE_DECIMALS)
    except (TypeError, ValueError):
        return None


def write_sample(
    worksheet,
    section_row: int,
    sample: dict[str, dict[int, list[str]]],
    columns_by_load: dict[str, int],
    warnings: list[str],
) -> int:
    """把一个样本的数据写进它的分区，返回成功写入的电压块数量。"""
    written = 0
    for filename, rows in sorted(sample.items()):
        resolved = parse_voltage_load(filename)
        if resolved is None:
            warn(warnings, f"文件名里解析不出电压/负载，已跳过：{filename}")
            continue
        voltage, load = resolved

        voltage_row = find_voltage_row(worksheet, section_row, voltage)
        if voltage_row is None:
            warn(warnings, f"模板里没有 {voltage}V 的电压块，已跳过：{filename}")
            continue

        column = columns_by_load.get(str(load))
        if column is None:
            warn(warnings, f"模板里没有 {load} 的负载列，已跳过：{filename}")
            continue

        wrote_any = False
        for order, fields in sorted(rows.items()):
            offset = (order - FIRST_HARMONIC) // HARMONIC_STEP
            if not 0 <= offset < ROWS_PER_VOLTAGE:
                continue
            target_row = voltage_row + offset

            limit = to_milli_ampere(fields[5]) if len(fields) > 5 else None
            reading = to_milli_ampere(fields[3]) if len(fields) > 3 else None
            if limit is None and reading is None:
                warn(warnings, f"{filename} 第 {order} 次数值无法解析，已跳过")
                continue

            if limit is not None:
                worksheet.cell(target_row, column, limit)
                worksheet.merge_cells(
                    start_row=target_row,
                    start_column=column,
                    end_row=target_row,
                    end_column=column + 1,
                )
                worksheet.cell(target_row, column).alignment = _CENTER
                wrote_any = True
            if reading is not None:
                worksheet.cell(target_row, column + READING_COLUMN_OFFSET, reading)
                wrote_any = True

        if wrote_any:
            written += 1
    return written


def _row_heights(worksheet, last_row: int) -> dict[int, float]:
    """取 1..last_row 的行高（取不到就用默认行高），供照片排版算高度。"""
    default = worksheet.sheet_format.defaultRowHeight or 15.0
    heights: dict[int, float] = {}
    for row in range(1, last_row + 1):
        dimension = worksheet.row_dimensions.get(row)
        height = dimension.height if dimension is not None else None
        heights[row] = float(height) if height else float(default)
    return heights


def zip_sources(
    directory: Path, model: str, target_dir: Path, warnings: list[str]
) -> Path | None:
    """把原始 txt 打包到 target_dir。

    用 DEFLATED 而不是 LZMA：LZMA 的 zip 在 Windows 资源管理器 / .NET 的
    Expand-Archive 里会报"不支持的压缩方法"，发给客户等于打不开。
    """
    zip_path = target_dir / f"{model}.zip"
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for txt in sorted(directory.rglob("*.txt")):
                archive.write(txt, arcname=txt.relative_to(directory).as_posix())
    except OSError as exc:
        warn(warnings, f"打包原始数据失败：{exc}")
        return None
    return zip_path


# ---------------------------------------------------------------- 日期
DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d")


def parse_start_date(value) -> date | None:
    """把界面/命令行给的文本解析成日期；解析不了返回 None。"""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for pattern in DATE_FORMATS:
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------- 主流程
def build_report(
    directory: str | Path,
    template: str | Path | None = None,
    *,
    photo: str | Path | None = None,
    work_order: str = "",
    start_date: str | date | None = None,
    output: str | Path | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> ReportResult:
    """生成谐波报告，返回结果对象；业务错误用 ok=False 表达，不抛异常。"""
    notify = on_progress or (lambda _msg: None)
    warnings: list[str] = []

    directory = Path(directory).expanduser()
    if not directory.is_dir():
        return ReportResult(False, f"文件夹不存在或不是目录：{directory}")

    if not any(directory.iterdir()):
        return ReportResult(False, f"文件夹是空的：{directory}")

    resolved_date = parse_start_date(start_date)
    if start_date not in (None, "") and resolved_date is None:
        return ReportResult(False, f"开始日期看不懂：{start_date}（请用 YYYY-MM-DD）")

    notify("正在解析样本数据…")
    measurements = collect_measurements(directory, warnings)
    if not measurements:
        return ReportResult(False, "该目录下没有找到任何含 .txt 的样本子文件夹。")

    notify("正在查找模板…")
    loads = detect_loads(directory)
    template_info = find_template(loads, template)
    if template_info is None:
        wanted = "-".join(f"{value}%" for value in loads) or "（未识别到负载）"
        hint = f"（指定路径不存在：{template}）" if template else ""
        return ReportResult(
            False,
            f"没有匹配负载 {wanted} 的模板。现有模板：{describe_templates()}。{hint}",
            warnings=warnings,
        )

    notify(f"正在打开模板：{template_info.name}")
    try:
        workbook = xl.load_workbook(template_info.path)
    except OSError as exc:
        return ReportResult(False, f"打开模板失败：{exc}")
    worksheet = workbook.active

    # openpyxl 装了 Pillow 时会把模板图片读进 _images 并在保存时写回一个
    # <drawing>；图片统一由 graphics 嫁接，这里先清空，否则输出里会出现两个
    # <drawing> 元素（Excel 直接打不开，报 Workbooks.Open 失败）。
    worksheet._images.clear()

    sections = section_rows(worksheet)
    if len(measurements) > len(sections):
        extra = list(measurements)[len(sections) :]
        return ReportResult(
            False,
            f"样本数 {len(measurements)} 超过模板容量 {len(sections)}。"
            f"请拆分批次后再跑，多出来的样本：{'、'.join(extra)}",
            warnings=warnings,
        )

    columns_by_load = load_columns(worksheet)
    if not columns_by_load:
        return ReportResult(False, "模板表头里没有找到任何负载列，请检查模板。")
    logging.getLogger(LOGGER_NAME).debug("负载列：%s", columns_by_load)

    # 列位置先定好：删除多余分区之后行号会变，但表头行和列号不变
    work_order_column = find_header_column(worksheet, "Work Order")
    comments_column = find_header_column(worksheet, "Comments")

    model = directory.name
    worksheet[MODEL_CELL] = model
    if resolved_date is not None:
        worksheet[START_DATE_CELL] = resolved_date

    total = len(measurements)
    ordered = sorted(measurements.items())
    for index, (section_row, (sample_name, sample)) in enumerate(
        zip(sections, ordered), start=1
    ):
        notify(f"正在写入样本 {index}/{total}：{sample_name}")
        worksheet.cell(section_row, SERIAL_COLUMN, sample_name)
        blocks = write_sample(worksheet, section_row, sample, columns_by_load, warnings)
        if blocks == 0:
            warn(warnings, f"样本 {sample_name} 没有写入任何数据，请检查文件内容")

    # 表格右边界在删行前定：几个模板画到不同列（2 负载到 P、3 负载到 S、4 负载到 V）
    table_last_row, right_column = table_bounds(worksheet, sections)
    if len(measurements) < len(sections):
        notify("正在裁掉没用到的分区…")
        last_row = trim_unused_sections(worksheet, sections, len(measurements))
    else:
        last_row = table_last_row

    # 框线必须在删行之后画：delete_rows 会把模板原有的边框一起抹掉。
    # 5.2 整块套一圈粗框线（标题行到表格末行），测试描述区 B8:P8 同样套一圈。
    outline_block(
        worksheet,
        find_section_row(worksheet, SECTION_DETAILS_LABEL) or TABLE_TOP_ROW,
        last_row,
        TABLE_FIRST_COLUMN,
        right_column,
    )
    description_row = find_description_row(worksheet)
    if description_row is not None:
        outline_block(
            worksheet,
            description_row,
            description_row,
            TABLE_FIRST_COLUMN,
            styled_last_column(worksheet, description_row),
        )

    notify("正在打包原始数据…")
    output_path = (
        Path(output).expanduser()
        if output
        else Path.cwd() / default_output_name(directory, template_info, start_date)
    )
    if output_path.suffix.lower() != ".xlsx":
        output_path = output_path.with_suffix(".xlsx")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    zip_path = zip_sources(directory, model, output_path.parent, warnings)

    if work_order_column is None:
        warn(warnings, "模板表头里找不到 Work Order 列，工令没有写入")
    elif work_order.strip():
        worksheet.cell(FIRST_SECTION_ROW, work_order_column, work_order.strip())
    else:
        logging.getLogger(LOGGER_NAME).info("没有填写工令，Work Order 保持模板原值")

    use_ole = False
    if zip_path is not None:
        if comments_column is None:
            warn(warnings, "模板表头里找不到 Comments 列，压缩包没法放进报告")
        else:
            use_ole = excel_available()
            if not use_ole:
                # 没有 Excel 就只能退回文字；真正的附件必须靠 OLE
                worksheet.cell(FIRST_SECTION_ROW, comments_column, zip_path.name)
                warn(
                    warnings,
                    "本机没有可用的 Excel，压缩包只能以文件名写在 Comments（不是附件）",
                )

    photo_path: Path | None = None
    if photo:
        candidate = Path(photo).expanduser()
        if candidate.is_file():
            photo_path = candidate
        else:
            return ReportResult(False, f"图片不存在：{photo}", warnings=warnings)

    notify("正在保存报告…")
    try:
        workbook.save(output_path)
    except OSError as exc:
        return ReportResult(False, f"保存报告失败（是否被 Excel 占用？）：{exc}")

    notify("正在处理 5.1 小节的图片…")
    details_row = find_section_row(worksheet, SECTION_DETAILS_LABEL)
    last_row = details_row - 1 if details_row else PHOTO_LAST_ROW
    try:
        inject_graphics(
            template_info.path,
            output_path,
            photo=photo_path,
            row_heights_pt=_row_heights(worksheet, last_row),
            last_row=last_row,
            max_width_emu=int(PHOTO_WIDTH_CM * 360_000),
        )
    except (GraphicsError, OSError) as exc:
        warn(warnings, f"模板图片没能带进报告：{exc}")

    if use_ole and zip_path is not None and comments_column is not None:
        notify("正在把原始数据嵌入报告…")
        anchor = f"{get_column_letter(comments_column)}{FIRST_SECTION_ROW}"
        try:
            embed_file(output_path, zip_path, anchor)
        except OleError as exc:
            warn(warnings, f"压缩包没能嵌入报告：{exc}")

    message = (
        f"已生成 {len(measurements)} 组样本的数据。\n报告：{output_path.resolve()}"
    )
    if zip_path:
        message += f"\n原始数据：{zip_path.resolve()}"
    if warnings:
        message += f"\n\n有 {len(warnings)} 条警告，详见 har.log。"
    return ReportResult(
        True,
        message,
        workbook_path=output_path,
        zip_path=zip_path,
        samples=len(measurements),
        warnings=warnings,
    )
