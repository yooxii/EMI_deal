"""模板骨架常量与资源位置。

这里的行号列号与 template/*.xlsx 的表结构一一对应；换模板时必须同步修改，
否则数据会填到错误的行列上。
"""

from __future__ import annotations

import sys
from pathlib import Path

APP_TITLE = "Harmonic 数据处理"

MODEL_CELL = "F5"  # 机种型号：与 B5 的 "PROJECT NAME" 同一行
SERIAL_COLUMN = 2  # B 列：S/N（模板里 B:C 已按分区纵向合并）
FIRST_SECTION_ROW = 45  # 5.2 表格的第一条数据行（第一个 S/N）
ROWS_PER_SECTION = 38  # 一个样本占 38 行 = 2 个电压块 × 19 行
ROWS_PER_VOLTAGE = 19  # 一个电压块里 19 个谐波次数
VOLTAGE_ROW_STEP = 19  # 同一样本内，第二个电压块与第一个的行距
VOLTAGE_COLUMN = 5  # E 列：Input voltage (Vac)
LOAD_HEADER_ROW = 43  # 负载表头行（"100% load" / "input 75w" ...）

# 一个负载块占 3 列：限值 | 空 | 读数。表头（第 43 行）落在限值列上。
READING_COLUMN_OFFSET = 2

FIRST_HARMONIC = 3  # 报表只登记奇次谐波，从 3 次开始
HARMONIC_STEP = 2
MAX_HARMONIC = FIRST_HARMONIC + (ROWS_PER_VOLTAGE - 1) * HARMONIC_STEP  # 39

UNIT_SCALE = 1000.0  # 数据文件单位是 A，报表要 mA
VALUE_DECIMALS = 3  # 抹掉 9.299999999999999 这类浮点噪声

START_DATE_CELL = "F6"  # TEST PERIOD 的开始日期；H6 有 =IF(F6>0,F6,"") 跟着显示

# 5.2 表格：B 列是左边界，最后一行要补 medium 底边（模板原本是 5 段样本）
TABLE_FIRST_COLUMN = 2
TABLE_TOP_ROW = 42  # 5.2 标题行，外框上边

# 5.2 表格里工令/附件名只写第一条数据行，后面的分区用公式引用上一段；
# 具体列号按表头文字现找（负载组数不同会改变列位置），这里不写死。

# 5.1 Test Setup：照片放示例照片的位置，宽 8 cm，高度不得越过 5.2 表头
PHOTO_WIDTH_CM = 8.0
PHOTO_LAST_ROW = 41  # 5.2 的标题在第 42 行，照片最多占到第 41 行
SECTION_DETAILS_LABEL = 5.2  # B 列里的 5.2 小节号，用来定位 5.1 的下边界

TEMPLATE_GLOB = "*.xlsx"  # 模板名形如 "2.2 Harmonic Current Test_100%-50%-25%"
TEMPLATE_NAME_MARK = "Harmonic"  # template/ 里 EMI 与谐波模板混放，靠这个区分
DEFAULT_TEMPLATE_DIR = "template"
FALLBACK_NAME_PREFIX = "Harmonic Current Test_"


def resource_dir() -> Path:
    """程序自带资源（template/）所在目录。

    打包后优先用 exe 同级目录里的 template/，现场可以直接改模板；没有的话
    退回 PyInstaller 的解包目录。
    """
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir / DEFAULT_TEMPLATE_DIR).is_dir():
            return exe_dir
        bundled = getattr(sys, "_MEIPASS", None)
        if bundled:
            return Path(bundled)
        return exe_dir
    # 源码运行时：本文件是 <项目根>/src/harmonic/config.py，模板在 <项目根>/template
    return Path(__file__).resolve().parents[2]


def template_dir() -> Path:
    return resource_dir() / DEFAULT_TEMPLATE_DIR
