from __future__ import annotations

from PySide6.QtWidgets import QLabel, QPlainTextEdit, QVBoxLayout, QWidget


class RawStreamWidget(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._text = QPlainTextEdit(self)
        self._text.setReadOnly(True)
        self._text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._text.setMaximumBlockCount(300)
        self._text.setUndoRedoEnabled(False)
        self._text.setToolTip("最近 300 个预览帧，按协议重建。不是串口全量日志。")
        self._text.setStyleSheet(
            "QPlainTextEdit { background-color: #111111; color: #EAEAEA; border: 1px solid #2A2A2A; }"
        )

        title = QLabel("HEX  ·  最近 300 个预览帧", self)
        title.setStyleSheet("color: #9BAAB6; padding: 4px;")
        root.addWidget(title)
        root.addWidget(self._text, 1)

    def append_frame(self, frame_no: int, payload: list[int], source: str = "串口") -> None:
        _ = frame_no, source
        normalized_payload = [max(0, min(255, int(v))) for v in payload[:128]]
        if len(normalized_payload) < 128:
            normalized_payload.extend([0] * (128 - len(normalized_payload)))
        length_byte = 128
        checksum = (length_byte + sum(normalized_payload)) & 0xFF
        full_frame = [0xAA, 0x55, length_byte, *normalized_payload, checksum]
        self._text.appendPlainText(bytes(full_frame).hex(" ").upper())
