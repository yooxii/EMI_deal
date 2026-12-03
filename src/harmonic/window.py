"""谐波(Harmonic Current)报告窗口。

合进 EMI_deal 之后界面用 Qt 重做，底层逻辑原样复用 :mod:`harmonic.report`：
解析仪器 txt → 填 2.2 模板 → 插 5.1 照片 → 嵌原始数据附件 → 存盘。

从主窗口「工具 → 谐波报告」打开。
"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path

from PySide6.QtCore import QDate, QTimer, Qt, QThread, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFileDialog,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .config import resource_dir
from .report import (
    build_report,
    default_output_name,
    parse_start_date,
    resolve_template,
)
from .template import list_templates

try:  # 单独跑 harmonic 包（比如命令行）时没有 gui，退化成不保存状态
    from gui.app_state import (
        KEY_HARMONIC_DATA,
        KEY_HARMONIC_DATE,
        KEY_HARMONIC_ORDER,
        KEY_HARMONIC_PHOTO,
        KEY_HARMONIC_RELATIVE,
        KEY_HARMONIC_TEMPLATE,
        shared_state,
    )
except ImportError:  # pragma: no cover - 只在脱离 GUI 运行时发生
    shared_state = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

STATE_SAVE_DELAY_MS = 300  # 输入变化后延迟落盘的防抖时间


class _ClickLabel(QLabel):
    """点一下就发信号的标签（用来切「绝对 / 相对」路径）。"""

    clicked = Signal()

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setStyleSheet("color:#1a5fb4;")
        self.setToolTip("点击在绝对路径 / 相对路径之间切换")

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class _Worker(QThread):
    """后台跑 build_report，避免模板加载（十几秒）把界面卡住。"""

    progress = Signal(str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, kwargs: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kwargs = kwargs

    def run(self) -> None:  # noqa: D102 - QThread 入口
        try:
            result = build_report(on_progress=self.progress.emit, **self._kwargs)
        except Exception:
            logger.exception("谐波报告生成失败")
            self.failed.emit(traceback.format_exc())
        else:
            self.done.emit(result)


class HarmonicPanel(QWidget):
    """谐波报告面板：选数据目录 → 自动配模板 → 填图/工令/日期 → 生成。

    作为主窗口的第二个 Tab 使用，不再是独立窗口。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._templates: dict[str, object] = {}
        self._worker: _Worker | None = None
        self._relative = False
        self._auto_template = True
        # 界面状态：与 EMI 页共用同一个 ui_state.json，键名带 harmonic_ 前缀
        self._state = shared_state() if shared_state is not None else None
        # True=退出时保存（出错/还没成功）；False=成功生成过，退出时保持已清理
        self._keep_state = True
        self._state_timer = QTimer(self)
        self._state_timer.setSingleShot(True)
        self._state_timer.setInterval(STATE_SAVE_DELAY_MS)
        self._state_timer.timeout.connect(self.save_state)
        self._build_ui()
        self._reload_templates()
        self.load_state()
        self.bind_state_tracking()

    # ---- 界面 ---------------------------------------------------------- #
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)

        box = QGroupBox("报告设置")
        grid = QGridLayout(box)
        outer.addWidget(box)

        # 数据目录
        grid.addWidget(QLabel("数据目录："), 0, 0)
        self.edit_data = QLineEdit()
        self.edit_data.setPlaceholderText(
            "选那个装着各样本子文件夹的目录（文件夹名=机种）"
        )
        grid.addWidget(self.edit_data, 0, 1, 1, 2)
        btn_data = QPushButton("浏览")
        btn_data.setMaximumWidth(48)
        btn_data.clicked.connect(self.pick_data)
        grid.addWidget(btn_data, 0, 3)

        # 负载组合
        grid.addWidget(QLabel("负载组合："), 1, 0)
        self.combo_loads = QComboBox()
        self.combo_loads.currentIndexChanged.connect(self._on_load_selected)
        grid.addWidget(self.combo_loads, 1, 1, 1, 2)
        btn_reload = QPushButton("刷新")
        btn_reload.setMaximumWidth(48)
        btn_reload.clicked.connect(self._reload_templates)
        grid.addWidget(btn_reload, 1, 3)

        # 模板路径（标签可点切绝对/相对）
        self.label_path_mode = _ClickLabel("模板文件(绝对)：")
        self.label_path_mode.clicked.connect(self.toggle_path_mode)
        grid.addWidget(self.label_path_mode, 2, 0)
        self.edit_template = QLineEdit()
        grid.addWidget(self.edit_template, 2, 1, 1, 2)
        btn_template = QPushButton("浏览")
        btn_template.setMaximumWidth(48)
        btn_template.clicked.connect(self.pick_template)
        grid.addWidget(btn_template, 2, 3)

        # 测试图片
        grid.addWidget(QLabel("测试图片："), 3, 0)
        self.edit_photo = QLineEdit()
        self.edit_photo.setPlaceholderText("5.1 小节要插入的照片（选填，宽固定 8 cm）")
        grid.addWidget(self.edit_photo, 3, 1, 1, 2)
        btn_photo = QPushButton("选择")
        btn_photo.setMaximumWidth(48)
        btn_photo.clicked.connect(self.pick_photo)
        grid.addWidget(btn_photo, 3, 3)

        # 工令 + 开始日期
        grid.addWidget(QLabel("工令："), 4, 0)
        self.edit_order = QLineEdit()
        self.edit_order.setPlaceholderText("写进 5.2 表格 Work Order 第一条（选填）")
        grid.addWidget(self.edit_order, 4, 1, 1, 2)

        grid.addWidget(QLabel("开始日期："), 5, 0)
        self.date_start = QDateEdit(QDate.currentDate())
        self.date_start.setCalendarPopup(True)
        self.date_start.setDisplayFormat("yyyy-MM-dd")
        self.date_start.setMaximumWidth(140)
        grid.addWidget(self.date_start, 5, 1)
        hint = QLabel("写进 F6，H6 的公式跟着显示")
        hint.setStyleSheet("color:#666;")
        grid.addWidget(hint, 5, 2, 1, 2)

        # 按钮
        buttons = QHBoxLayout()
        self.btn_start = QPushButton("开始")
        self.btn_start.setMinimumWidth(90)
        self.btn_start.clicked.connect(self.start_processing)
        self.btn_clear = QPushButton("清空")
        self.btn_clear.clicked.connect(self.clear_inputs)
        self.btn_close = QPushButton("关闭")
        self.btn_close.clicked.connect(self.close)
        buttons.addStretch(1)
        buttons.addWidget(self.btn_start)
        buttons.addWidget(self.btn_clear)
        buttons.addWidget(self.btn_close)
        buttons.addStretch(1)
        outer.addLayout(buttons)
        outer.addStretch(1)

        self.status = QLabel("就绪")
        status_row = QHBoxLayout()
        status_row.addWidget(self.status, 1)
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(160)
        self.progress.setVisible(False)
        status_row.addWidget(self.progress)
        outer.addLayout(status_row)

    def _show_status(self, text: str) -> None:
        self.status.setText(text)

    # ---- 界面状态 ------------------------------------------------------ #
    def load_state(self) -> None:
        """恢复上次的输入（模板路径、数据目录、图片、工令、日期、路径显示模式）。"""
        if self._state is None:
            return
        state = self._state

        saved_template = str(state.get(KEY_HARMONIC_TEMPLATE, "") or "")
        if saved_template:
            self._relative = bool(state.get(KEY_HARMONIC_RELATIVE, False))
            self.label_path_mode.setText(
                "模板文件(相对)：" if self._relative else "模板文件(绝对)："
            )
            self.edit_template.setText(saved_template)
            self._auto_template = False

        self.edit_data.setText(str(state.get(KEY_HARMONIC_DATA, "") or ""))
        self.edit_photo.setText(str(state.get(KEY_HARMONIC_PHOTO, "") or ""))
        self.edit_order.setText(str(state.get(KEY_HARMONIC_ORDER, "") or ""))

        saved_date = QDate.fromString(str(state.get(KEY_HARMONIC_DATE, "")), Qt.ISODate)
        if saved_date.isValid():
            self.date_start.setDate(saved_date)

        logger.info("谐波页界面状态已恢复: %s", self._state.path)

    def save_state(self) -> None:
        """把当前输入写进 ui_state.json（异常退出后重开能恢复）。"""
        if self._state is None:
            return
        self._state.update(
            {
                KEY_HARMONIC_DATA: self.edit_data.text(),
                KEY_HARMONIC_TEMPLATE: self.edit_template.text(),
                KEY_HARMONIC_PHOTO: self.edit_photo.text(),
                KEY_HARMONIC_ORDER: self.edit_order.text(),
                KEY_HARMONIC_DATE: self.date_start.date().toString(Qt.ISODate),
                KEY_HARMONIC_RELATIVE: self._relative,
            }
        )

    def _schedule_state_save(self, *_args) -> None:
        """输入变化后延迟落盘，避免每个字符都写一次磁盘。"""
        self._keep_state = True  # 有新输入 = 退出时该保存
        self._state_timer.start()

    def bind_state_tracking(self) -> None:
        """所有输入控件的变化都触发一次延迟保存。"""
        for widget in (self.edit_data, self.edit_photo, self.edit_order):
            widget.textChanged.connect(self._schedule_state_save)
        self.edit_template.textChanged.connect(self._schedule_state_save)
        self.date_start.dateChanged.connect(self._schedule_state_save)
        self.combo_loads.currentIndexChanged.connect(self._schedule_state_save)

    def flush_state(self) -> None:
        """主窗口退出前调用：该存的存，成功生成过的那次则保持已清理。"""
        if self._state_timer.isActive():
            self._state_timer.stop()
        if self._keep_state:
            self.save_state()
            return
        if self._state is not None:
            self._state.discard_harmonic_data()
            logger.info("谐波报告已成功生成，退出时不再保留这一批的输入。")

    def drop_state_after_success(self) -> None:
        """报告成功后丢掉这次落盘的输入：下次打开不恢复（界面上不动，想清就按清空）。"""
        self._state_timer.stop()
        self._keep_state = False
        if self._state is not None:
            self._state.discard_harmonic_data()
        logger.info("谐波报告生成成功，界面状态已清理（下次打开不恢复这一批的输入）")

    # ---- 模板与路径 ---------------------------------------------------- #
    def _reload_templates(self) -> None:
        self._templates = {info.label: info for info in list_templates()}
        self.combo_loads.blockSignals(True)
        self.combo_loads.clear()
        self.combo_loads.addItems(list(self._templates))
        self.combo_loads.blockSignals(False)
        if self._templates:
            self.combo_loads.setCurrentIndex(0)
            self._set_template_path(next(iter(self._templates.values())).path)
            self._auto_template = True
            self._show_status(f"已找到 {len(self._templates)} 套谐波模板")
        else:
            self._show_status(f"template/ 里没有谐波模板：{resource_dir()}")

    def _on_load_selected(self, _index: int) -> None:
        info = self._templates.get(self.combo_loads.currentText())
        if info is not None:
            self._set_template_path(info.path)
            self._auto_template = False

    def _base_dir(self) -> Path:
        return resource_dir()

    def _format_path(self, path) -> str:
        path = Path(path)
        if not self._relative:
            return str(path)
        try:
            return str(path.relative_to(self._base_dir()))
        except ValueError:
            return str(path)  # 跨盘符或不在程序目录下，保持绝对

    def _set_template_path(self, path) -> None:
        self.edit_template.setText(self._format_path(path))

    def toggle_path_mode(self) -> None:
        current = self.edit_template.text().strip()
        self._relative = not self._relative
        self.label_path_mode.setText(
            "模板文件(相对)：" if self._relative else "模板文件(绝对)："
        )
        if current:
            path = Path(current)
            if not path.is_absolute():
                path = self._base_dir() / path
            self._set_template_path(path)

    def _resolved_template(self) -> str | None:
        text = self.edit_template.text().strip().strip('"')
        if not self._auto_template and text:
            path = Path(text)
            return str(path if path.is_absolute() else self._base_dir() / path)
        return text or None

    # ---- 选择文件 ------------------------------------------------------ #
    def pick_data(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "选择数据目录")
        if not chosen:
            return
        self.edit_data.setText(chosen)
        info = resolve_template(chosen, None)
        if info is not None:
            self._auto_template = True
            self._set_template_path(info.path)
            label = getattr(info, "label", "")
            if label in self._templates:
                self.combo_loads.setCurrentText(label)

    def pick_template(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "选择模板文件",
            str(self._base_dir() / "template"),
            "Excel 模板 (*.xlsx)",
        )
        if chosen:
            self._set_template_path(chosen)
            self._auto_template = False

    def pick_photo(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "选择测试图片",
            str(self._base_dir()),
            "图片 (*.jpg *.jpeg *.png *.bmp *.gif)",
        )
        if chosen:
            self.edit_photo.setText(chosen)

    def clear_inputs(self) -> None:
        """清空输入，并把已保存的界面状态一起丢掉（下次打开是干净界面）。"""
        self.edit_data.clear()
        self.edit_photo.clear()
        self.edit_order.clear()
        self.date_start.setDate(QDate.currentDate())
        self._auto_template = True
        self._state_timer.stop()
        if self._state is not None:
            self._state.discard_harmonic_data()
        self._keep_state = True
        self.save_state()
        self._show_status("已清空输入（模板路径保留）")
        logger.info("谐波页已清空输入内容（保留了模板路径）。")

    # ---- 生成 ---------------------------------------------------------- #
    def start_processing(self) -> None:
        if self._worker is not None:
            return
        directory = self.edit_data.text().strip().strip('"')
        if not directory:
            QMessageBox.warning(self, "提示", "请先选择数据目录")
            return
        if not Path(directory).is_dir():
            QMessageBox.warning(self, "提示", f"目录不存在：{directory}")
            return

        photo = self.edit_photo.text().strip().strip('"')
        if photo and not Path(photo).is_file():
            QMessageBox.warning(self, "提示", f"图片不存在：{photo}")
            return

        start_text = self.date_start.date().toString("yyyy-MM-dd")
        if parse_start_date(start_text) is None:
            QMessageBox.warning(self, "提示", "开始日期不正确")
            return

        template = self._resolved_template()
        info = resolve_template(directory, template)
        suggestion = default_output_name(directory, info, start_text)
        chosen, _ = QFileDialog.getSaveFileName(
            self,
            "保存报告",
            str(Path(directory).parent / suggestion),
            "Excel 报告 (*.xlsx)",
        )
        if not chosen:
            self._show_status("已取消")
            return

        self._set_busy(True)
        self._keep_state = True  # 开跑就把这批输入当"要保留"，成功后才清
        self._worker = _Worker(
            {
                "directory": directory,
                "template": template,
                "photo": photo or None,
                "work_order": self.edit_order.text().strip(),
                "start_date": start_text,
                "output": chosen,
            }
        )
        # build_report 的 on_progress 由 _Worker 注入，这里只接信号
        self._worker.progress.connect(self._show_status)
        self._worker.done.connect(self._on_done)
        self._worker.failed.connect(self._on_failed)
        self._worker.finished.connect(self._on_thread_finished)
        self._worker.start()

    def _set_busy(self, busy: bool) -> None:
        for widget in (
            self.btn_start,
            self.btn_clear,
            self.edit_data,
            self.edit_template,
            self.edit_photo,
            self.edit_order,
            self.combo_loads,
            self.date_start,
        ):
            widget.setEnabled(not busy)
        self.progress.setVisible(busy)
        self.progress.setRange(0, 0)  # 不确定进度，滚动条
        if busy:
            self._show_status("正在处理…")

    def _on_done(self, result) -> None:
        if not result.ok:
            QMessageBox.warning(self, "失败", result.message)
            return
        self.drop_state_after_success()
        QMessageBox.information(self, "完成", result.message)

    def _on_failed(self, text: str) -> None:
        logger.error("谐波报告异常\n%s", text)
        QMessageBox.critical(self, "出错", f"处理时发生意外错误：\n{text[:800]}")

    def _on_thread_finished(self) -> None:
        self._set_busy(False)
        if self._worker is not None:
            self._worker.deleteLater()
        self._worker = None

    def is_busy(self) -> bool:
        """还在跑报告时为 True（主窗口据此提示别关程序）。"""
        return self._worker is not None


__all__ = ["HarmonicPanel"]
