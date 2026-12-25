from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from core.csv_io import iter_csv_records
from core.dataset_store import catalog, metadata, run_dir
from ui.dataset_dialog import DatasetDialog
from ui.main_window import MainWindow

ENGINE = os.getenv("EASYCCD_REPLAY_ENGINE")


class DatasetDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.w = MainWindow()
        self.addCleanup(self.w.close)
        self.w._dataset_root = Path(folder.name)
        self.d = DatasetDialog(self.w)
        self.addCleanup(self.d.reject)
        self.assertIn(self.w._dataset_action, self.w._tools_menu.actions())
        mock = patch.object(QMessageBox, "warning")
        self.warning = mock.start()
        self.addCleanup(mock.stop)

    def test_demo_navigation_and_labels(self) -> None:
        self.d.demo()
        view = self.d.view
        self.assertEqual(view.index.item["frames"], 5)
        self.assertEqual(view.labels.count(), 3)
        view.pos.setValue(4)
        self.assertIn("帧号 5", view.location.text())
        view.mark.click()
        view.pos.setValue(5)
        view.save.click()
        self.warning.assert_called_once()
        self.assertEqual(view.labels.count(), 3)
        view.mark.click()
        view.peaks.setCurrentIndex(0)
        view.save.click()
        self.assertEqual(view.labels.count(), 4)
        view.labels.setCurrentRow(1)
        view.jump()
        self.assertEqual(view.pos.value(), 2)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            view.remove.click()
        self.assertEqual(view.labels.count(), 3)
        self.d.query.setText("不匹配")
        self.assertFalse(self.d.run.isEnabled())
        self.assertIsNone(view.index)
        self.d.query.clear()
        self.d.listing.setCurrentRow(0)
        self.assertEqual(self.d.view.index.labels[-1]["batch"], 2)

    def test_live_serial_to_archive_with_bad_packet(self) -> None:
        self.w.set_connection_state(True)
        self.w._pause_preview.setChecked(True)
        manager = self.w._serial_manager
        manager.register_callback(self.w._serial_controller.on_serial_payload)
        payload = bytes(range(128))
        packet = bytes([170, 85, 128]) + payload + bytes([(128 + sum(payload)) % 256])

        def feed() -> None:
            manager._buffer.extend(packet[:-1] + b"\xff" + packet * 200)
            manager._parse_frames_from_buffer()
            self.app.activeModalWidget().accept()

        with patch("ui.dataset_dialog.ask_metadata", return_value=metadata("实测模拟")):
            QTimer.singleShot(40, feed)
            self.d.live()
        self.warning.assert_not_called()
        item = catalog(self.w._dataset_root)[0]
        self.assertEqual((item["frames"], item["acquisition"]["bad_packets"]), (200, 1))
        source = run_dir(self.d.root, item["id"]) / "raw.csv.gz"
        self.assertEqual(next(iter_csv_records(source)).pixels, tuple(range(128)))
        self.assertEqual(self.w._record_batches, [])
        self.assertTrue(self.w._connected)

    def test_live_connection_lost_is_not_published(self) -> None:
        self.w.set_connection_state(True)

        def disconnect() -> None:
            self.w._capture.push([88] * 128, 1, 8.0)
            self.w.set_connection_state(False)

        with patch("ui.dataset_dialog.ask_metadata", return_value=metadata("中断模拟")):
            QTimer.singleShot(30, disconnect)
            self.d.live()
        self.warning.assert_called_once()
        self.assertFalse(catalog(self.d.root))
        self.assertEqual(len(list(self.d.root.glob("pending/*/live.ccdpart"))), 1)

    @unittest.skipUnless(ENGINE, "Set EASYCCD_REPLAY_ENGINE for integration")
    def test_firmware_report_from_gui(self) -> None:
        self.d.demo()
        with patch("ui.dataset_dialog.choose_engine", return_value=ENGINE), \
             patch.object(QMessageBox, "question", return_value=QMessageBox.No) as result:
            self.d.run.click()
        self.warning.assert_not_called()
        self.assertIn("2/3", result.call_args.args[-1])
        results = list(self.d.root.glob("reports/*/result.json"))
        self.assertEqual(len(results), 1)
        with patch("ui.dataset_dialog.QFileDialog.getExistingDirectory", return_value=str(results[0].parent)), \
             patch.object(QMessageBox, "information") as delta:
            self.d.compare()
            self.assertIn("符合数变化 +0", delta.call_args.args[-1])
