"""把原始数据压缩包作为 OLE 对象真正嵌进报告。

在 Comments 单元格里写文件名只是文本，双击没有任何东西；要做出"双击能打开原
文件"的附件，得用 Excel 的 OLEObjects.Add 内嵌（Packager 对象），也就是必须借
pywin32 驱动一次 Excel。

代价：需要本机装 Excel，一次约 2~4 秒；所以调用方先用 excel_available() 探一下，
没有 Excel 就退回写文件名。
"""

from __future__ import annotations

import contextlib
import logging
from pathlib import Path

from .log import LOGGER_NAME


class OleError(RuntimeError):
    """嵌入 OLE 对象失败。"""


def excel_available() -> bool:
    """本机能不能被 COM 驱动（装了 Excel + pywin32）。"""
    try:
        import win32com.client
    except ImportError:
        return False
    try:
        application = win32com.client.Dispatch("Excel.Application")
    except Exception:
        return False
    with contextlib.suppress(Exception):
        application.Quit()
    return True


def embed_file(
    workbook_path: Path,
    file_path: Path,
    anchor_cell: str,
    label: str | None = None,
) -> None:
    """把 file_path 作为 OLE 对象嵌进 workbook 的 anchor_cell 位置。

    失败抛 OleError（调用方负责降级提示）。
    """
    try:
        import win32com.client
    except ImportError as exc:  # pragma: no cover - 没装 pywin32
        raise OleError(f"没有 pywin32，无法嵌入附件：{exc}") from exc

    logger = logging.getLogger(LOGGER_NAME)
    application = None
    workbook = None
    try:
        application = win32com.client.Dispatch("Excel.Application")
        application.Visible = False
        application.DisplayAlerts = False
        workbook = application.Workbooks.Open(str(workbook_path))
        worksheet = workbook.Worksheets(1)
        cell = worksheet.Range(anchor_cell)

        # 参数顺序：ClassType, Filename, Link, DisplayAsIcon,
        #           IconFileName, IconIndex, IconLabel
        ole_object = worksheet.OLEObjects().Add(
            None, str(file_path), False, True, "", 0, label or file_path.name
        )
        # 顺序很关键：包图标保持长宽比，先设 Height 再设 Width 会按比例把高度
        # 撑到 39pt（行高才 18），图标就跨到下面几行去。必须 Width → Height。
        size = min(max(float(cell.Height), 12.0), 20.0)
        ole_object.Width = size
        ole_object.Height = size
        ole_object.Top = float(cell.Top)
        ole_object.Left = float(cell.Left) + 2.0

        workbook.Save()
        logger.info("已把 %s 作为 OLE 对象嵌入 %s", file_path.name, anchor_cell)
    except OleError:
        raise
    except Exception as exc:
        raise OleError(f"嵌入 OLE 对象失败：{exc}") from exc
    finally:
        try:
            if workbook is not None:
                workbook.Close(SaveChanges=True)
        except Exception:
            pass
        try:
            if application is not None:
                application.Quit()
        except Exception:
            pass
