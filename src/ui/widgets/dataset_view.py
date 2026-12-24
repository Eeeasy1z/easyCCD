from __future__ import annotations

from bisect import bisect_right
from pathlib import Path
from tempfile import SpooledTemporaryFile

import pyqtgraph as pg
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton,
    QSlider, QSpinBox, QVBoxLayout, QWidget,
)

from core.dataset_lab import read_labels, save_labels
from core.dataset_store import Cancel, verify


class FrameIndex:
    """A session-local 128-byte row cache; no Python int per pixel retained."""
    def __init__(self, root: Path, key: str, cancelled: Cancel) -> None:
        self.root = root
        self.data = SpooledTemporaryFile(max_size=8 * 1024 * 1024)
        try:
            self.item = verify(root, key, preview=self.data, cancelled=cancelled)
            self.labels = read_labels(root, self.item)
            self.offsets = []
            self.starts = {}
            offset = 0
            for batch, lo, hi in self.item["segments"]:
                self.offsets.append(offset)
                self.starts[(batch, lo)] = offset
                offset += hi - lo + 1
        except BaseException:
            self.data.close()
            raise

    def key_at(self, index: int) -> tuple[int, int]:
        seg = bisect_right(self.offsets, index) - 1
        batch, lo, _ = self.item["segments"][seg]
        return batch, lo + index - self.offsets[seg]

    def position(self, batch: int, frame: int) -> int:
        for b, lo, hi in self.item["segments"]:
            if batch == b and lo <= frame <= hi:
                return self.starts[(b, lo)] + frame - lo
        raise ValueError("标注不在实验内")


class DatasetView(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.index: FrameIndex | None = None
        self.anchor: tuple[int, int] | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 0, 0, 0)
        self.title = QLabel()
        self.title.setTextFormat(Qt.PlainText)
        self.title.setStyleSheet("font-size:18px; font-weight:bold")
        self.quality = QLabel()
        self.quality.setWordWrap(True)
        self.quality.setTextFormat(Qt.PlainText)
        self.quality.setStyleSheet("color:#a1b6c8")
        layout.addWidget(self.title)
        layout.addWidget(self.quality)
        self.plot = pg.PlotWidget(background="#10181f")
        self.plot.setMinimumHeight(160)
        self.plot.setMenuEnabled(False)
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.hideButtons()
        self.plot.showGrid(x=True, y=True, alpha=.18)
        self.plot.setRange(xRange=(0, 127), yRange=(0, 255), padding=.02)
        self.curve = self.plot.plot(pen=pg.mkPen("#4cd9ca", width=2), fillLevel=0, brush=(38, 160, 158, 36))
        layout.addWidget(self.plot, 3)
        bar = QHBoxLayout()
        self.pos = QSpinBox()
        self.pos.setPrefix("第 ")
        self.pos.setSuffix(" 帧")
        self.slider = QSlider(Qt.Horizontal)
        self.location = QLabel()
        self.location.setStyleSheet("color:#57d8ed")
        self.pos.valueChanged.connect(self.slider.setValue)
        self.slider.valueChanged.connect(self.pos.setValue)
        self.slider.valueChanged.connect(self.draw)
        for widget in (self.pos, self.slider, self.location):
            bar.addWidget(widget)
        layout.addLayout(bar)
        layout.addWidget(QLabel("标注期望峰数   ·   默认只标当前帧；标一段请先设起点，再移动到末帧。"))
        row = QHBoxLayout()
        self.mark = QPushButton("设起点")
        self.mark.clicked.connect(self.toggle_anchor)
        self.peaks = QComboBox()
        self.peaks.addItems(["0 峰", "1 峰", "2 峰", "3 峰", "4 峰", "≥5 峰"])
        self.peaks.setCurrentIndex(1)
        self.note = QLineEdit()
        self.note.setPlaceholderText("依据或现象，如：门前单线，录像 00:12")
        self.note.setMaxLength(250)
        self.save = QPushButton("保存标注")
        self.save.setObjectName("primary")
        self.save.clicked.connect(self.add_label)
        for widget in (self.mark, self.peaks, self.note, self.save):
            row.addWidget(widget)
        layout.addLayout(row)
        self.labels = QListWidget()
        self.labels.setMinimumHeight(82)
        self.labels.itemClicked.connect(self.jump)
        layout.addWidget(self.labels, 2)
        bottom = QHBoxLayout()
        self.status = QLabel()
        self.remove = QPushButton("删除选中标注")
        self.remove.clicked.connect(self.remove_label)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.remove)
        layout.addLayout(bottom)
        self.load(None)

    def load(self, index: FrameIndex | None) -> None:
        if self.index:
            self.index.data.close()
        self.index = index
        self.anchor = None
        self.mark.setText("设起点")
        self.note.clear()
        self.labels.clear()
        self.curve.clear()
        self.location.clear()
        self.status.clear()
        self.setEnabled(index is not None)
        if not index:
            self.title.setToolTip("")
            self.quality.setToolTip("")
            self.title.setText("选择实验查看原始波形")
            self.quality.setText("没有实车？点击「载入示例」，用 5 帧合成数据试一下。")
            return
        item = index.item
        self.title.setText(item["name"][:45])
        self.title.setToolTip(" · ".join(str(item[k]) for k in ("id", "created", "firmware", "note")))
        self.quality.setToolTip(str(item.get("acquisition") or "导入或中断恢复：无串口统计"))
        overwritten = "未知" if item["unknown_overwrites"] else item["overwritten"]
        self.quality.setText(f'{item["frames"]:,} 帧  /  {len(item["segments"])} 段  /  跳号 {item["gaps"]}  /  覆盖 {overwritten}'
                             f'  /  0 或 255 像素 {item["rail_pixels"]/(128*item["frames"]):.1%}'
                             f'  /  压缩后 {item["bytes"]/1024:,.1f} KiB')
        self.pos.setRange(1, item["frames"])
        self.slider.setRange(1, item["frames"])
        self.slider.setValue(1)
        self.draw()
        self.refresh_labels()

    def draw(self) -> None:
        if not self.index:
            return
        i = self.slider.value() - 1
        self.index.data.seek(i * 128)
        self.curve.setData(list(self.index.data.read(128)))
        batch, frame = self.index.key_at(i)
        self.location.setText(f"批次 {batch}   帧号 {frame}")

    def toggle_anchor(self) -> None:
        self.anchor = None if self.anchor else self.index.key_at(self.slider.value() - 1)
        self.mark.setText(f"取消起点 {self.anchor[0]}:{self.anchor[1]}" if self.anchor else "设起点")

    def add_label(self) -> None:
        batch, end = self.index.key_at(self.slider.value() - 1)
        first, start = self.anchor or (batch, end)
        if first != batch or start > end:
            QMessageBox.warning(self, "标注未保存", "请在同批次起点之后选择结束帧。")
            return
        label = dict(batch=batch, start=start, end=end, peaks=self.peaks.currentIndex(), note=self.note.text())
        if self._save([*self.index.labels, label]):
            if self.anchor:
                self.toggle_anchor()
            self.note.clear()

    def remove_label(self) -> None:
        row = self.labels.currentRow()
        if row >= 0 and QMessageBox.question(self, "删除标注", "删除所选区间？原始帧和历史报告不会改变。") == QMessageBox.Yes:
            self._save(self.index.labels[:row] + self.index.labels[row + 1:])

    def _save(self, labels: list[dict]) -> bool:
        idx = self.index
        try:
            idx.labels = save_labels(idx.root, idx.item["id"], labels, idx.labels)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "标注未保存", str(exc))
            return False
        self.refresh_labels()
        return True

    def refresh_labels(self) -> None:
        self.labels.clear()
        count = 0
        for label in self.index.labels:
            count += label["end"] - label["start"] + 1
            peaks = "≥5" if label["peaks"] == 5 else str(label["peaks"])
            self.labels.addItem(f'批次 {label["batch"]}    帧 {label["start"]}–{label["end"]}    ·    {peaks} 峰    {label["note"]}')
        self.status.setText(f'已标注 {count:,} / {self.index.item["frames"]:,} 帧    ·    点击区间定位起点')

    def jump(self) -> None:
        label = self.index.labels[self.labels.currentRow()]
        self.slider.setValue(1 + self.index.position(label["batch"], label["start"]))
