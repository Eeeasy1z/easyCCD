from __future__ import annotations

import csv
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from comm.serial_manager import SerialManager
from ui.main_window import MainWindow


def packet(data: list[int]) -> bytes:
    return bytes([0xAA, 0x55, 128, *data, (128 + sum(data)) & 255])


class ProtocolTests(unittest.TestCase):
    def test_resync_split_header_bad_length_checksum_and_back_to_back(self) -> None:
        port = SerialManager()
        received = Mock()
        port.register_callback(received)
        data = list(range(128))
        good = packet(data)
        port._buffer.extend(bytes(160) + good[:1])
        port._parse_frames_from_buffer()
        bad_len = good[:2] + b"\x7f" + good[3:]
        bad_sum = good[:-1] + bytes([good[-1] ^ 1])
        port._buffer.extend(good[1:] + bad_len + bad_sum + good * 2)
        port._parse_frames_from_buffer()
        self.assertEqual(port.get_stats(), (3, 3, 2))
        self.assertEqual([call.args[:2] for call in received.call_args_list], [(data, i) for i in (1, 2, 3)])
        self.assertFalse(port._buffer)

    def test_read_error_notifies_once(self) -> None:
        port = SerialManager()
        port._serial = Mock(is_open=True, in_waiting=1)
        port._serial.read.side_effect = OSError("unplugged")
        error = Mock()
        port.register_error_callback(error)
        port._receive_loop()
        error.assert_called_once_with("unplugged")
