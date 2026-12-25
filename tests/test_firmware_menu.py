from __future__ import annotations

import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtWidgets import QApplication

from core.csv_io import CsvCancelled
from ui.controllers import firmware_replay_controller as controller
from ui.main_window import MainWindow

SAMPLE = Path(__file__).parent / "fixtures/synthetic_raw.csv"
ENGINE = os.getenv("EASYCCD_REPLAY_ENGINE")


class FirmwareMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.window = MainWindow()
        self.addCleanup(self.window.close)
        self.assertIn(self.window._compare_action, self.window._tools_menu.actions())
        self.frames = self.window._playback_frames
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.prepare = stack.enter_context(patch.object(self.window._serial_controller, "prepare_playback"))
        self.dialog = stack.enter_context(patch.object(controller, "QFileDialog"))
        self.dialog.getOpenFileName.side_effect = [(str(SAMPLE), ""), (ENGINE or "ccd_replay.exe", "")]
        self.box = stack.enter_context(patch.object(controller, "QMessageBox"))

    def tearDown(self) -> None:
        self.prepare.assert_not_called()
        self.assertIs(self.frames, self.window._playback_frames)

    def test_no_engine_selected(self) -> None:
        self.dialog.getOpenFileName.side_effect = [(str(SAMPLE), ""), ("", "")]
        with patch.object(controller, "run_csv_task") as worker:
            self.window._compare_action.trigger()
            worker.assert_not_called()
        self.dialog.getSaveFileName.assert_not_called()

    def test_cancel_or_error(self) -> None:
        self.dialog.getSaveFileName.return_value = ("out.csv", "")
        for error in (CsvCancelled(), ValueError("格式不符")):
            self.dialog.getOpenFileName.side_effect = [(str(SAMPLE), ""), ("ccd_replay.exe", "")]
            with patch.object(controller, "analyze", side_effect=error):
                self.window._compare_action.trigger()
        self.box.critical.assert_called_once_with(self.window, "三档寻线对比失败", "格式不符")
        self.box.information.assert_not_called()

    @unittest.skipUnless(ENGINE, "Set EASYCCD_REPLAY_ENGINE to the robot host build")
    def test_real_menu_creates_report(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "结果.csv"
            self.dialog.getSaveFileName.return_value = (str(target), "")
            self.window._compare_action.trigger()
            self.box.critical.assert_not_called()
            self.box.information.assert_called_once()
            self.assertIn("5 帧 / 3 个连续片段", self.box.information.call_args.args[-1])
            self.assertIn("32:40;80:88", target.read_text(encoding="utf-8-sig"))
