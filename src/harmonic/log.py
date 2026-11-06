"""日志与警告汇总。

打包成 exe 后 stdout 基本不可见，所有给人看的诊断信息都要落到 har.log；
警告还会同时汇总进 ReportResult.warnings，最后在完成弹窗里告诉用户。
"""

from __future__ import annotations

import contextlib
import logging
import sys
import tempfile
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "har"


def prepare_console() -> None:
    """让控制台能打印简体中文。

    Windows 控制台默认跟随本地代码页（本机是 cp950），print 简体字会抛
    UnicodeEncodeError 把整轮打断——报告其实已经存好了。这里把输出代码页切到
    UTF-8，并给 stdout/stderr 加上 errors="replace" 兜底。
    """
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:  # 没有控制台（双击运行）时忽略
            pass
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", errors="replace")


def log_file() -> Path:
    """独立运行时的日志位置；合进 EMI_deal 后统一走主程序的 root logger。"""
    program_dir = (
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[2]  # <项目根>/src/harmonic/log.py
    )
    for base in (program_dir, Path(tempfile.gettempdir())):
        path = base / "harmonic.log"
        try:
            with open(path, "a", encoding="utf-8"):
                pass
            return path
        except OSError:
            continue
    return Path(tempfile.gettempdir()) / "harmonic.log"


def setup_logging(verbose: bool = False) -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    if logger.handlers:  # 幂等：GUI 里重复进入也只有一个 handler
        return logger
    logger.setLevel(logging.DEBUG)
    handler = RotatingFileHandler(
        log_file(), maxBytes=1_000_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
    logger.addHandler(handler)
    if verbose:
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(console)
    return logger


def warn(warnings: list[str], text: str) -> None:
    """警告同时进日志和结果汇总——只 print 的话打包成 exe 后用户根本看不到。"""
    warnings.append(text)
    logging.getLogger(LOGGER_NAME).warning(text)
