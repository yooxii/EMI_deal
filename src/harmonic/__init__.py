"""谐波(Harmonic Current)测试数据整理工具。

对外只需要两样东西：build_report() 干活，ReportResult 收结果。
模块按职责划分：

    config.py      模板骨架常量、资源路径
    log.py         日志与警告汇总
    datasource.py  txt 解析
    template.py    模板定位与工作表结构
    report.py      写表、保存、打包（主流程）
    gui.py         tkinter 界面
    cli.py         命令行入口
"""

from __future__ import annotations

from .report import ReportResult, build_report

__all__ = ["ReportResult", "build_report"]
