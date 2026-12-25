from __future__ import annotations

from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import QLabel, QSizePolicy, QVBoxLayout, QWidget


class _BinaryStrip(QLabel):
    """按像素索引等分宽度，不依赖空格和方块字形的字体宽度。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._axis: tuple[float, float, float, float] | None = None

    def set_axis(self, zero: float, pitch: float, start: float, end: float) -> None:
        self._axis = (zero, pitch, start, end)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        bits = self.text()
        if not bits:
            return
        painter = QPainter(self)
        dark, light = QColor("#111111"), QColor("#EAEAEA")
        pitch = self.width() / len(bits)
        zero, pitch, start, end = self._axis or (pitch / 2, pitch, 0.0, float(self.width()))
        for index, bit in enumerate(bits):
            left = round(max(start, zero + (index - 0.5) * pitch))
            right = round(min(end, zero + (index + 0.5) * pitch))
            if right > left:
                painter.fillRect(left, 0, right - left, self.height(), light if bit == "█" else dark)
        painter.end()


class BinaryPreviewWidget(QWidget):
    POINT_COUNT = 128

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self._title = QLabel("二值化  ·  128 像素", self)
        self._title.setStyleSheet("color: #EAEAEA;")

        self._strip = _BinaryStrip(self)
        self._strip.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self._strip.setMinimumHeight(32)

        layout.addWidget(self._title)
        layout.addWidget(self._strip)

    def set_pixel_axis(self, zero: float, pitch: float, start: float, end: float) -> None:
        self._strip.set_axis(zero, pitch, start, end)

    def update_from_payload(self, payload: list[int], threshold: int = 128, invert: bool = False) -> None:
        normalized = [max(0, min(255, int(value))) for value in payload[: self.POINT_COUNT]]
        if len(normalized) < self.POINT_COUNT:
            normalized.extend([0] * (self.POINT_COUNT - len(normalized)))
        mapping = "亮块 ≥ 阈值" if invert else "亮块 < 阈值"
        self._title.setText(f"二值化  ·  128 像素  ·  {mapping} {threshold}")
        bits: list[str] = []
        for value in normalized:
            bit_is_one = value >= threshold
            if invert:
                bit_is_one = not bit_is_one
            bits.append(" " if bit_is_one else "█")
        self._strip.setText("".join(bits))
