"""An optional local experiment library, independent of ordinary recording/playback."""
from __future__ import annotations

import csv
import zlib
from pathlib import Path
from typing import TYPE_CHECKING, Callable

import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from core.csv_io import CsvCancelled
from core.dataset_lab import describe, evaluate, save_labels
from core.dataset_live import LiveSession, recover
from core.dataset_store import SPLITS, archive, catalog, extract, metadata
from ui.controllers.csv_task import run_csv_task
from ui.controllers.firmware_replay_controller import choose_engine
from ui.widgets.dataset_view import DatasetView, FrameIndex

if TYPE_CHECKING:
    from ui.main_window import MainWindow

ERRORS = (OSError, ValueError, TypeError, KeyError, EOFError, zlib.error, csv.Error)
GROUPS = ("调参  /  dev", "验收  /  test", "演示  /  demo")
STYLE = """
QDialog { background:#10171e; color:#e9f2fa }
QLabel { color:#d9e6ef; }
QLineEdit, QListWidget, QSpinBox, QComboBox { background:#141f29; color:#dce9f1; border:1px solid #304452;
   border-radius:5px; padding:6px; }
QListWidget::item { padding:8px; border-bottom:1px solid #253441; }
QListWidget::item:selected { background:#1b4452; color:white; }
QPushButton { background:#20313f; border:1px solid #344b59; padding:7px 11px; color:#e9f2fa; border-radius:5px; }
QPushButton:hover { background:#2d4959; }
QPushButton#primary { background:#147b77; border-color:#319e93; color:white; font-weight:bold; }
QPushButton#primary:hover { background:#168f87; }
QPushButton:disabled { color:#758590; background:#1b242c; border-color:#263540; }
QSlider::groove:horizontal { background:#2e424e; height:5px; }
QSlider::handle:horizontal { background:#52d6ca; width:13px; margin:-4px 0; border-radius:6px; }
"""


def button(title: str, fn: Callable, primary: bool = False) -> QPushButton:
    btn = QPushButton(title)
    btn.setAutoDefault(False)
    if primary:
        btn.setObjectName("primary")
    btn.clicked.connect(fn)
    return btn


def ask_metadata(parent: QWidget, name: str, split: int) -> dict | None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("实验信息")
    dialog.setMinimumWidth(480)
    form = QFormLayout(dialog)
    fields = {}
    for key, label, hint in [("name", "实验名称 *", "例：门前弱线 · 第 3 趟"), ("route", "路段 / 方向", "初赛 3→5 门前"),
                             ("light", "灯位 / 曝光", "左右灯 40%，固定曝光 A"), ("firmware", "采集固件", "烧录版本 SHA，未知可留空"),
                             ("note", "备注", "车号、传感器高度、车速、异常现象")]:
        fields[key] = QLineEdit()
        fields[key].setMaxLength(180)
        fields[key].setPlaceholderText(hint)
        form.addRow(label, fields[key])
    fields["name"].setText(name)
    group = QComboBox()
    group.addItems(GROUPS)
    group.setCurrentIndex(split)
    form.addRow("用途", group)
    actions = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    actions.accepted.connect(dialog.accept)
    actions.rejected.connect(dialog.reject)
    form.addRow(actions)
    try:
        if dialog.exec():
            return metadata(**{k: field.text() for k, field in fields.items()}, split=SPLITS[group.currentIndex()])
        return None
    finally:
        dialog.deleteLater()


def record_live(parent: QWidget, window: MainWindow, root: Path, meta: dict) -> dict:
    if not window._connected or window._recording:
        raise ValueError("请先在主窗口连接串口，并结束普通录制。")
    dialog = QDialog(parent)
    dialog.setWindowTitle("采集到实验库")
    dialog.setMinimumWidth(460)
    layout = QVBoxLayout(dialog)
    title = QLabel()
    title.setTextFormat(Qt.PlainText)
    title.setText("●  正在采集    " + meta["name"][:36])
    title.setStyleSheet("font-size:18px; color:#52d6ca")
    count = QLabel("等待第一帧…")
    layout.addWidget(title)
    layout.addWidget(count)
    plot = pg.PlotWidget(background="#10181f")
    plot.setRange(xRange=(0, 127), yRange=(0, 255), padding=.02)
    plot.setMouseEnabled(x=False, y=False)
    plot.showGrid(x=True, y=True, alpha=.2)
    curve = plot.plot(pen=pg.mkPen("#4cd9ca", width=2))
    layout.addWidget(plot)
    layout.addWidget(QLabel("直接写入磁盘，不受普通录制上限影响。关闭此窗口也会结束采集。"))
    layout.addWidget(button("结束并归档", dialog.accept, True))
    manager = window._serial_manager
    bad_start = manager.get_stats()[2]
    info = dict(port=window._port_combo.currentText(), baud=window._baud_combo.currentText())
    session = LiveSession(root, window._capture, meta)
    timer = QTimer(dialog)

    def poll() -> None:
        if not window._connected or session.writer.error:
            dialog.reject()
        else:
            pixels = session.writer.latest
            if pixels is not None:
                curve.setData(list(pixels))
            count.setText(f"已写入 {session.writer.written:,} 帧    ·    坏包 {manager.get_stats()[2]-bad_start}"
                          f"    ·    队列拒绝 {session.writer.dropped} 帧")

    timer.timeout.connect(poll)
    timer.start(150)
    try:
        dialog.exec()
    finally:
        timer.stop()
        session.detach()
        dialog.deleteLater()
    interrupted = not window._connected
    info["bad_packets"] = max(0, manager.get_stats()[2] - bad_start)
    return run_csv_task(parent, "结束采集并压缩归档", lambda stop: session.finish(
        interrupted=interrupted, acquisition=info, cancelled=stop))


class DatasetDialog(QDialog):
    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.window = window
        self.setWindowTitle("EasyCCD  ·  数据集实验室")
        self.setStyleSheet(STYLE)
        self.resize(1080, 690)
        self.items = []
        self.root = window._dataset_root
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        header = QHBoxLayout()
        heading = QLabel("数据集实验室")
        heading.setStyleSheet("font-size:22px; font-weight:bold;")
        header.addWidget(heading)
        header.addStretch()
        for title, fn in [("切换目录", self.choose_root), ("载入示例", self.demo), ("恢复中断", self.restore),
                          ("导入原始 CSV", self.add), ("串口直录", self.live)]:
            header.addWidget(button(title, fn, title == "串口直录"))
        layout.addLayout(header)
        body = QHBoxLayout()
        left = QWidget()
        left.setFixedWidth(285)
        sidebar = QVBoxLayout(left)
        sidebar.setContentsMargins(0, 0, 0, 0)
        self.group = QComboBox()
        self.group.addItems(GROUPS)
        self.query = QLineEdit()
        self.query.setPlaceholderText("查名称、路段、光照、固件、备注…")
        self.listing = QListWidget()
        self.listing.setWordWrap(True)
        self.run = button("回归筛选结果", self.regression, True)
        self.export = button("导出选中实验的原始 CSV", self.export_raw)
        for widget in (self.group, self.query, self.listing, self.export, self.run):
            sidebar.addWidget(widget)
        body.addWidget(left)
        self.view = DatasetView(self)
        body.addWidget(self.view, 1)
        layout.addLayout(body, 1)
        footer = QHBoxLayout()
        self.path = QLabel()
        self.path.setStyleSheet("color:#99b4c5")
        self.path.setTextFormat(Qt.PlainText)
        footer.addWidget(self.path, 1)
        footer.addWidget(button("对比两次回归", self.compare))
        footer.addWidget(button("打开实验库", self.open_folder))
        footer.addWidget(button("返回主窗口", self.accept))
        layout.addLayout(footer)
        self.group.currentIndexChanged.connect(self.filter)
        self.query.textChanged.connect(self.filter)
        self.listing.currentRowChanged.connect(self.select)
        self.refresh()

    def refresh(self, item: dict | None = None) -> None:
        self.items = []
        self.path.setText(str(self.root)[-88:])
        self.path.setToolTip(str(self.root))
        try:
            warnings = []
            self.items = catalog(self.root, warnings=warnings)
            if warnings:
                QMessageBox.warning(self, "以下实验清单损坏，已从列表和筛选回归中排除", "\n".join(warnings[:8]))
        except ERRORS as exc:
            QMessageBox.warning(self, "实验库读取失败", str(exc))
        if item:
            self.group.setCurrentIndex(SPLITS.index(item["split"]))
            self.query.clear()
        self.filter()
        if item and item["id"] in self.keys():
            self.listing.setCurrentRow(self.keys().index(item["id"]))

    def keys(self) -> list[str]:
        return [self.listing.item(i).data(Qt.UserRole) for i in range(self.listing.count())]

    def filter(self) -> None:
        self.listing.clear()
        self.view.load(None)
        self.export.setEnabled(False)
        query = self.query.text().strip().casefold()
        for item in self.items:
            if item["split"] != SPLITS[self.group.currentIndex()]:
                continue
            if query not in " ".join(item[k] for k in ("name", "route", "light", "firmware", "note", "id")).casefold():
                continue
            row = QListWidgetItem(f'{item["name"][:26]}\n{item["route"] or "未填路段"}   ·   {item["frames"]:,} 帧')
            row.setData(Qt.UserRole, item["id"])
            row.setToolTip("\n".join(item[k] for k in ("id", "created", "name", "light", "firmware", "note")))
            self.listing.addItem(row)
        self.run.setText(f"回归筛选结果  ·  {self.listing.count()} 场")
        self.run.setEnabled(bool(self.listing.count()))

    def select(self, row: int) -> None:
        self.view.load(None)
        self.export.setEnabled(False)
        if row < 0:
            return
        key = self.listing.item(row).data(Qt.UserRole)
        try:
            idx = run_csv_task(self, "校验原始数据，建立波形索引", lambda stop: FrameIndex(self.root, key, stop))
            self.view.load(idx)
            self.export.setEnabled(True)
        except CsvCancelled:
            self.listing.setCurrentRow(-1)
        except ERRORS as exc:
            QMessageBox.warning(self, "无法打开实验", str(exc))

    def choose_root(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择实验库根目录", str(self.root))
        if path:
            self.window._dataset_root = self.root = Path(path)
            self.refresh()

    def open_folder(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.root)))
        except OSError as exc:
            QMessageBox.warning(self, "无法打开实验库", str(exc))

    def demo(self) -> None:
        sample = Path(__file__).resolve().parents[2] / "tests/fixtures/synthetic_raw.csv"
        try:
            item = archive(self.root, sample, metadata("合成示例 · 弱线与双线", route="模拟信号", split="demo"))
            labels = [dict(batch=1, start=i, end=i, peaks=i - 1, note=note)
                      for i, note in enumerate(("空白", "弱亮线", "双亮线"), 1)]
            save_labels(self.root, item["id"], labels, [])
            self.refresh(item)
        except ERRORS as exc:
            self.group.setCurrentIndex(2)
            QMessageBox.information(self, "示例", str(exc))

    def add(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 EasyCCD v2 原始帧", str(self.window._default_record_dir), "CSV (*.csv)")
        if not path:
            return
        try:
            meta = ask_metadata(self, Path(path).stem, self.group.currentIndex())
            if meta:
                self.refresh(run_csv_task(self, "校验并压缩入库", lambda stop: archive(self.root, Path(path), meta, cancelled=stop)))
        except CsvCancelled:
            return
        except ERRORS as exc:
            QMessageBox.warning(self, "导入失败", str(exc))

    def live(self) -> None:
        try:
            if not self.window._connected or self.window._recording:
                raise ValueError("请先返回主窗口连接串口，并结束普通录制。")
            meta = ask_metadata(self, self.window._scene_label.text(), 1 if self.group.currentIndex() == 1 else 0)
            if meta:
                self.refresh(record_live(self, self.window, self.root, meta))
        except CsvCancelled:
            QMessageBox.information(self, "归档已取消", "原始记录仍在 pending 中，可用「恢复中断」处理。")
        except ERRORS as exc:
            QMessageBox.warning(self, "采集未入库", str(exc))

    def restore(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "仅恢复已停止的录制，未写完的末行会跳过", str(self.root / "pending"),
                                              "中断记录 (live.ccdpart)")
        if not path:
            return
        try:
            self.refresh(run_csv_task(self, "恢复完整记录，保留原文件", lambda stop: recover(self.root, Path(path), cancelled=stop)))
        except CsvCancelled:
            return
        except ERRORS as exc:
            QMessageBox.warning(self, "恢复失败", str(exc))

    def export_raw(self) -> None:
        key = self.view.index.item["id"]
        path, _ = QFileDialog.getSaveFileName(self, "导出到新文件", str(self.root / f"{key}.csv"), "CSV (*.csv)")
        if path:
            try:
                run_csv_task(self, "校验并导出", lambda stop: extract(self.root, key, Path(path), cancelled=stop))
            except CsvCancelled:
                return
            except ERRORS as exc:
                QMessageBox.warning(self, "导出失败", str(exc))

    def regression(self) -> None:
        engine = choose_engine(self)
        if not engine:
            return
        keys = self.keys()
        try:
            result = run_csv_task(self, f"回归 {len(keys)} 场实验", lambda stop: evaluate(
                self.root, keys, Path(engine), cancelled=stop))
            if QMessageBox.question(self, "回归完成", f"{describe(result)}\n\n{result}\n打开报告目录？") == QMessageBox.Yes:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(result)))
        except CsvCancelled:
            return
        except ERRORS as exc:
            QMessageBox.warning(self, "未发布报告", str(exc))

    def compare(self) -> None:
        reports = self.root / "reports"
        selections = []
        for title in ("选择基准报告目录（包含 result.json）", "选择候选报告目录（包含 result.json）"):
            folder = QFileDialog.getExistingDirectory(self, title, str(reports))
            if not folder:
                return
            selections.append(Path(folder))
        try:
            delta = run_csv_task(self, "核对数据和标注版本", lambda _: describe(selections[1], selections[0]))
            QMessageBox.information(self, "回归对比", delta)
        except ERRORS as exc:
            QMessageBox.warning(self, "无法比较", str(exc))

    def done(self, result: int) -> None:
        self.view.load(None)
        super().done(result)
