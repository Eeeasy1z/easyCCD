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


class CaptureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        ports = patch.object(SerialManager, "scan_ports", return_value=["COM_TEST"])
        ports.start()
        self.addCleanup(ports.stop)
        self.w = MainWindow()
        self.w._preview_timer.stop()
        self.w.set_connection_state(True)
        self.serial = self.w._serial_controller
        self.rec = self.w._recording_controller

    def tearDown(self) -> None:
        if self.w._recording:
            self.rec.stop_recording_and_store_batch(warn_empty=False)
        self.w._record_batches.clear()
        self.w.close()
        self.app.processEvents()

    def test_burst_freeze_filter_and_stop_before_next_preview(self) -> None:
        self.w._on_add_filter_step()
        self.w._pause_preview.setChecked(True)
        self.rec.toggle_recording()
        self.assertFalse(self.w._capacity_spin.isEnabled())
        port = self.w._serial_manager
        port.register_callback(self.serial.on_serial_payload)
        data = [0, 255] * 64
        port._buffer.extend(packet(data) * 500)
        with patch("comm.serial_manager.time.time", return_value=1700000000.25), patch.object(
            self.w, "render_frame_views", wraps=self.w.render_frame_views
        ) as draw:
            thread = threading.Thread(target=port._parse_frames_from_buffer)
            thread.start()
            thread.join(3)
            self.assertFalse(thread.is_alive())
            self.serial.preview_tick()
            draw.assert_not_called()
            self.assertEqual(len(self.w._recorded_frames), 500)
            self.assertIn("499", self.w._stream_stats.text())
            self.w._pause_preview.setChecked(False)
            self.serial.preview_tick()
            self.serial.preview_tick()
            draw.assert_called_once()
            self.assertEqual(self.w._latest_frame_no, 500)
            self.assertNotEqual(self.w._latest_filtered_payload, data)
            self.serial.on_serial_payload(data, 501, 1700000000.5)
            self.rec.toggle_recording()
        batch = self.w._record_batches[0]
        self.assertEqual(len(batch.frames), 501)
        self.assertEqual(batch.frames[499], (500, 1700000000.25, data))
        self.assertEqual(batch.frames[500], (501, 1700000000.5, data))
        self.assertEqual(batch.overwritten, 0)

    def test_unplug_stores_rolling_batch_and_export_metadata(self) -> None:
        self.w._capacity_spin.setValue(100)
        self.w._scene_label.setText("门前,开灯")
        self.rec.toggle_recording()
        for i in range(120):
            self.serial.on_serial_payload([i] * 128, i, 1700000000.0 + i)
        self.serial.on_receive_error(self.serial._connect_attempt_id, "断线")
        self.assertFalse(self.w._connected)
        self.assertFalse(self.w._recording)
        batch = self.w._record_batches[0]
        self.assertEqual(batch.overwritten, 20)
        self.assertEqual([f[0] for f in batch.frames], list(range(20, 120)))
        self.assertIn("覆盖 20", self.w._batch_list_table.item(0, 0).text())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "case.csv"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")), patch.object(
                QMessageBox, "information"
            ):
                self.assertTrue(self.rec.export_batches())
            with path.open(encoding="utf-8-sig", newline="") as stream:
                rows = list(csv.reader(stream))
            self.assertEqual(rows[1][4:132], ["20"] * 128)
            self.assertEqual(rows[1][132:], ["raw", "20", "门前,开灯"])
            self.assertEqual(len(rows), 101)
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(path), "")):
                self.w._load_playback_csv()
            self.assertEqual(self.w._playback_frames, batch.frames)
            self.assertIn("门前,开灯", self.w._frame_label.text())

    def test_close_cancel_or_failed_export_keeps_data_and_old_file(self) -> None:
        self.rec.toggle_recording()
        self.serial.on_serial_payload([1] * 128, 1, 1.25)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            self.assertFalse(self.w.close())
        self.assertFalse(self.w._recording)
        self.assertEqual(len(self.w._record_batches), 1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")):
                self.assertFalse(self.w.close())
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "previous.csv"
                path.write_bytes(b"previous")
                with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")), patch.object(
                    Path, "replace", side_effect=OSError("locked")
                ), patch.object(QMessageBox, "critical"):
                    self.assertFalse(self.w.close())
                self.assertEqual(path.read_bytes(), b"previous")
                self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual(len(self.w._record_batches), 1)

    def test_close_exports_all_even_with_selection(self) -> None:
        for i in (1, 2):
            self.rec.toggle_recording()
            self.serial.on_serial_payload([i] * 128, i, float(i))
            self.rec.toggle_recording()
        self.w._batch_list_table.selectRow(0)
        self.assertEqual(self.w.get_selected_batch_index(), 0)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "all.csv"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "")), patch.object(
                QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes
            ), patch.object(QMessageBox, "information"):
                self.assertTrue(self.rec.handle_unsaved_batches_on_close())
            with path.open(encoding="utf-8-sig", newline="") as stream:
                self.assertEqual([row[1] for row in csv.reader(stream)], ["批次", "1", "2"])
        self.assertFalse(self.w._record_batches)

    def test_preview_bounded_and_cancel_import_keeps_recording(self) -> None:
        self.rec.toggle_recording()
        with patch.object(QFileDialog, "getOpenFileName", return_value=("", "")):
            self.w._load_playback_csv()
        self.assertTrue(self.w._connected and self.w._recording)
        view = self.w._raw_stream_widget
        for i in range(350):
            view.append_frame(i, [i % 256] * 128)
        self.assertEqual(view._text.document().blockCount(), 300)
        self.assertTrue(view._text.document().firstBlock().text().startswith("AA 55 80 32"))
        self.w._binary_preview_widget.update_from_payload([0] * 128)
        self.assertLess(self.w._binary_preview_widget.minimumSizeHint().width(), 600)

    def test_binary_tracks_zoom_and_threshold_tab_refreshes(self) -> None:
        self.w.show()
        self.app.processEvents()
        self.w._on_data_received([10] * 64 + [200] * 64, 1, 1.0)
        self.w._tabs.setCurrentIndex(2)
        self.app.processEvents()
        self.assertNotEqual(self.w._threshold_compare_table.item(0, 1).text(), "-")
        strip = self.w._binary_preview_widget._strip
        original = strip._axis
        self.assertIsNotNone(original)
        self.w._waveform_widget._plot.setXRange(30, 60, padding=0)
        self.app.processEvents()
        self.assertGreater(strip._axis[1], original[1] * 3)

    def test_late_connection_cannot_take_over_playback(self) -> None:
        self.w.set_connection_state(False)
        self.serial._connecting = True
        old_id = self.serial._connect_attempt_id
        old_manager = self.w._serial_manager
        self.serial.prepare_playback()
        self.serial.on_connect_result(True, "", "COM_TEST", 115200, old_id)
        self.assertIsNot(old_manager, self.w._serial_manager)
        self.assertFalse(self.w._connected)
