"""读取 EMC Partner 导出的谐波 txt。

数据目录下一级子文件夹 = 一个样本(S/N)，文件夹里的每个 txt 对应一个
电压/负载组合，文件名里的前两个数字就是电压和负载。
"""

from __future__ import annotations

import re
from pathlib import Path

from .config import FIRST_HARMONIC, HARMONIC_STEP, MAX_HARMONIC
from .log import warn


def read_text(path: Path) -> str:
    """读取仪器导出的文本。

    仪器默认 UTF-8，但从别处转手过的文件可能是 GBK；一个编码不符的文件就会抛
    UnicodeDecodeError 让整轮白跑。这里逐级回退，latin-1 保证不失败。
    """
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "gbk"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1")


def parse_harmonic_file(path: Path) -> dict[int, list[str]]:
    """解析一个 txt，返回 {谐波次数: 该行各列}。

    键是谐波次数而不是列表下标——数据文件偶尔缺行（仪器中断、被裁剪），
    按下标对齐会让后面所有次数整体错位，而且错得很安静。
    """
    rows: dict[int, list[str]] = {}
    started = False
    for line in read_text(path).splitlines():
        if not started:
            # 表头单位行（含 "[A]"）之后才是数据
            if "[A]" in line:
                started = True
            continue

        fields = [item.strip() for item in line.split("\t")]
        if not fields or not fields[0]:
            continue
        try:
            order = int(fields[0])
        except ValueError:
            continue

        if order > MAX_HARMONIC:  # 40 次之后是另一个测试段，不再收集
            break
        if order >= FIRST_HARMONIC and order % HARMONIC_STEP == 1:
            rows[order] = fields
    return rows


def collect_measurements(
    directory: Path, warnings: list[str]
) -> dict[str, dict[str, dict[int, list[str]]]]:
    """收集目录下一级子文件夹里的 txt：{样本名: {文件名: {次数: 行}}}。

    空文件夹直接丢弃——否则它会占掉一个报表分区，还会让后面的样本整体后移。
    """
    result: dict[str, dict[str, dict[int, list[str]]]] = {}
    for folder in sorted(p for p in directory.iterdir() if p.is_dir()):
        files = sorted(folder.glob("*.txt"))
        if not files:
            warn(warnings, f"跳过空文件夹（无 .txt）：{folder.name}")
            continue
        parsed = {}
        for txt in files:
            try:
                parsed[txt.name] = parse_harmonic_file(txt)
            except OSError as exc:
                warn(warnings, f"读取失败，已跳过 {txt.name}：{exc}")
        if not parsed:
            continue
        result[folder.name] = parsed
    return result


def parse_voltage_load(filename: str) -> tuple[int, int] | None:
    """从 "230Vac-100%.txt" 里取 (电压, 负载)。"""
    numbers = re.findall(r"\d+", filename)
    if len(numbers) < 2:
        return None
    return int(numbers[0]), int(numbers[1])
