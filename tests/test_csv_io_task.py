from __future__ import annotations

import os
import sys
import threading
import tempfile
from unittest.mock import patch
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget
from core.csv_io import CsvCancelled
from ui.controllers.csv_task import _TaskDialog, run_csv_task


class CsvTaskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_cancel_and_parent_close_wait_for_worker(self) -> None:
        parent = QWidget()
        parent.show()
        observed = []

        def operation(cancelled):
            observed.append(threading.get_ident())
            while not cancelled():
                threading.Event().wait(0.005)
            raise CsvCancelled()

        def cancel():
            dialog = parent.findChild(_TaskDialog)
            self.assertIsNotNone(dialog)
            parent.close()
            observed.append(parent.isVisible())
            dialog.reject()
        QTimer.singleShot(40, cancel)
        with self.assertRaises(CsvCancelled):
            run_csv_task(parent, "test", operation)
        self.assertNotEqual(observed[0], threading.get_ident())
        self.assertTrue(observed[1])
        parent.close()

    def test_result_and_failure_return_to_caller(self) -> None:
        parent = QWidget()
        self.assertEqual(run_csv_task(parent, "test", lambda cancelled: 42), 42)

        def fail(cancelled):
            raise OSError("failure")
        with self.assertRaisesRegex(OSError, "failure"):
            run_csv_task(parent, "test", fail)
        parent.close()

    def test_large_export_and_import_use_worker(self) -> None:
        from ui.main_window import MainWindow
        from ui.controllers.recording_controller import RecordingBatch
        window = MainWindow()
        frames = [(i, float(i), [255] * 128) for i in range(2200)]
        batch = RecordingBatch(0.0, 2200.0, frames)
        window._record_batches = [batch]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "large.csv"
            with patch("ui.controllers.recording_controller.QFileDialog.getSaveFileName", return_value=(str(path), "")), \
                 patch("ui.controllers.recording_controller.QMessageBox.information"), \
                 patch("ui.controllers.recording_controller.run_csv_task", wraps=run_csv_task) as export_task:
                self.assertTrue(window._recording_controller.export_batches(force_all=True))
                export_task.assert_called_once()
            self.assertGreaterEqual(path.stat().st_size, 1024 * 1024)
            with patch("ui.controllers.playback_controller.QFileDialog.getOpenFileName", return_value=(str(path), "")), \
                 patch("ui.controllers.playback_controller.run_csv_task", wraps=run_csv_task) as import_task:
                window._load_playback_csv()
                import_task.assert_called_once()
            self.assertEqual(len(window._playback_frames), 2200)
        window.close()
