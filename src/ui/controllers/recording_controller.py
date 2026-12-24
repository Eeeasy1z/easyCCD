from __future__ import annotations

import csv
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QFileDialog, QMessageBox, QTableWidgetItem


@dataclass
class RecordingBatch:
    started_at: float
    ended_at: float
    frames: list[tuple[int, float, list[int]]]
    overwritten: int = 0
    scene: str = ""


class RecordingController:
    def __init__(self, window) -> None:
        self._window = window
        self._window._record_batches = []
        self._scene = ""

    def choose_default_record_dir(self) -> None:
        selected_dir = QFileDialog.getExistingDirectory(
            self._window,
            "设置默认录制目录",
            str(self._window._default_record_dir),
        )
        if not selected_dir:
            return
        self._window._default_record_dir = Path(selected_dir)
        self._window.set_status_text(f"状态: 默认目录已设置 {self._window._default_record_dir}")

    def reset_default_record_dir(self) -> None:
        self._window._default_record_dir = self._window._app_data_dir
        self._window.set_status_text(f"状态: 默认目录已恢复 {self._window._default_record_dir}")

    def on_capacity_changed(self, value: int) -> None:
        if self._window._recording:
            return
        self._window._record_capacity = int(value)
        self._window._recorded_frames = deque(maxlen=int(value))
        self.refresh_stats()

    def refresh_stats(self) -> None:
        window = self._window
        _, received, bad = window._serial_manager.get_stats()
        cached = len(window._recorded_frames) + sum(len(batch.frames) for batch in window._record_batches)
        window.set_stats_counts(received, bad, cached)

    def build_auto_filename(self) -> str:
        return f"ccd_batch_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"

    def _refresh_batch_list_ui(self) -> None:
        table = self._window._batch_list_table
        table.blockSignals(True)
        table.clearContents()
        table.setRowCount(len(self._window._record_batches))
        for idx, batch in enumerate(self._window._record_batches, start=1):
            duration = max(0.0, batch.ended_at - batch.started_at)
            title = f"批次{idx} · {batch.scene or '未标注'}"
            info = f"{len(batch.frames)} 帧 / {duration:.1f}s"
            if batch.overwritten:
                info = f"覆盖 {batch.overwritten} · {len(batch.frames)} 帧"
            item = QTableWidgetItem(f"{title}\n{info}")
            item.setToolTip(item.text())
            item.setForeground(QColor("#EAEAEA"))
            item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            table.setItem(idx - 1, 0, item)
        table.blockSignals(False)
        self._window._play_batch_button.setEnabled(False)
        self._window._remove_batch_button.setEnabled(False)
        self._window._unsaved_recording = bool(self._window._record_batches)
        self._window._refresh_export_action_state()
        self.refresh_stats()

    def toggle_recording(self) -> None:
        if self._window._recording:
            self.stop_recording_and_store_batch()
            return

        window = self._window
        window._recorded_frames.clear()
        window._record_started_at = datetime.now().timestamp()
        self._scene = window._scene_label.text().strip()
        window._scene_label.setEnabled(False)
        window._capacity_spin.setEnabled(False)
        window._capture.start(window._recorded_frames)
        window._recording = True
        window._set_record_button_state(True)
        window.set_status_text("状态: 正在录制原始帧")
        self.update_record_runtime_label()

    def stop_recording_and_store_batch(self, warn_empty: bool = True) -> None:
        window = self._window
        written = window._capture.stop()
        window._recording = False
        window._scene_label.setEnabled(True)
        window._capacity_spin.setEnabled(True)
        window._set_record_button_state(False)
        ended_at = datetime.now().timestamp()
        started_at = window._record_started_at
        window._record_started_at = None
        window._record_runtime_label.setStyleSheet("")
        window._record_runtime_label.setText("录制: 00:00 | FPS: 0.00")
        if not window._recorded_frames:
            if warn_empty:
                QMessageBox.warning(window, "提示", "未录制到任何数据帧。")
            window.set_status_text("状态: 录制结束（0帧）")
            return

        frames = list(window._recorded_frames)
        window._recorded_frames.clear()
        overwritten = max(0, written - len(frames))
        window._record_batches.append(RecordingBatch(started_at or ended_at, ended_at, frames, overwritten, self._scene))
        window.set_status_text(f"状态: 已暂存 {len(frames)} 帧，覆盖 {overwritten} 帧，待导出")
        self._refresh_batch_list_ui()

    def play_selected_batch(self) -> None:
        index = self._window.get_selected_batch_index()
        if index < 0 or index >= len(self._window._record_batches):
            return
        batch = self._window._record_batches[index]
        self._window._playback_frames = list(batch.frames)
        self._window._playback_batch_ids = [index + 1] * len(batch.frames)
        self._window._playback_scenes = {index + 1: batch.scene}
        self._window._playback_index = 0
        self._window._playback_controller._enable_loaded_playback_controls(len(self._window._playback_frames))
        self._window._playback_controller.apply_playback_speed()
        self._window._playback_controller.show_playback_frame(0)
        self._window.set_status_text(f"状态: 回放缓存批次{index + 1}，共 {len(batch.frames)} 帧")

    def delete_selected_batch(self) -> None:
        index = self._window.get_selected_batch_index()
        if index < 0 or index >= len(self._window._record_batches):
            return
        del self._window._record_batches[index]
        self._window.set_status_text(f"状态: 已删除缓存批次{index + 1}")
        self._refresh_batch_list_ui()

    def export_batches(self, force_all: bool = False) -> bool:
        if not self._window._record_batches:
            QMessageBox.information(self._window, "提示", "当前没有可导出的暂存批次。")
            return False

        selected_index = -1 if force_all else self._window.get_selected_batch_index()
        export_all = selected_index < 0
        if export_all:
            selected_batches = list(enumerate(self._window._record_batches, start=1))
        else:
            selected_batches = [(selected_index + 1, self._window._record_batches[selected_index])]

        base_name = self.build_auto_filename().replace(".csv", "")
        default_filename = f"{base_name}_selected.csv" if not export_all else f"{base_name}_all.csv"
        selected_path, _ = QFileDialog.getSaveFileName(
            self._window,
            "导出暂存录制数据",
            str(self._window._default_record_dir / default_filename),
            "CSV 文件 (*.csv)",
        )
        if not selected_path:
            return False

        target = Path(selected_path)
        temp_path = None
        try:
            if target.suffix.lower() != ".csv":
                target = target.with_suffix(".csv")
            target.parent.mkdir(parents=True, exist_ok=True)
            header = ["schema_version", "批次", "帧号", "时间戳"] + [f"像素{i}" for i in range(128)]
            with NamedTemporaryFile(mode="w", dir=target.parent, newline="", encoding="utf-8-sig", delete=False) as csv_file:
                temp_path = Path(csv_file.name)
                writer = csv.writer(csv_file)
                writer.writerow([*header, "数据来源", "批次覆盖帧数", "场景标签"])
                for batch_idx, batch in selected_batches:
                    scene = batch.scene
                    if scene.startswith(("=", "+", "-", "@")):
                        scene = "'" + scene  # 避免表格软件把标签当作公式
                    for frame_no, timestamp, payload in batch.frames:
                        writer.writerow(["v2", batch_idx, frame_no, f"{timestamp:.6f}", *payload, "raw", batch.overwritten, scene])
            temp_path.replace(target)
        except (OSError, ValueError, csv.Error) as exc:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            QMessageBox.critical(self._window, "导出失败", f"导出失败: {exc}")
            return False

        frame_count = sum(len(batch.frames) for _, batch in selected_batches)
        # 文件对话框也会处理断线信号，期间可能新暂存了一批。只移除实际写出的批次。
        exported = {id(batch) for _, batch in selected_batches}
        self._window._record_batches = [b for b in self._window._record_batches if id(b) not in exported]
        self._window.set_status_text(f"状态: 已导出 {len(selected_batches)} 批，共 {frame_count} 帧")
        self._refresh_batch_list_ui()
        QMessageBox.information(self._window, "导出成功", f"已导出 {len(selected_batches)} 批（{frame_count} 帧）到:\n{target}")
        return True

    def calculate_record_metrics(self) -> tuple[float, float]:
        if self._window._record_started_at is None:
            return 0.0, 0.0
        duration_seconds = max(0.0, datetime.now().timestamp() - self._window._record_started_at)
        if duration_seconds <= 0:
            return duration_seconds, 0.0
        return duration_seconds, self._window._capture.written / duration_seconds

    def update_record_runtime_label(self) -> None:
        duration_seconds, avg_fps = self.calculate_record_metrics()
        total_seconds = int(duration_seconds)
        minutes = total_seconds // 60
        seconds = total_seconds % 60
        overwritten = max(0, self._window._capture.written - self._window._record_capacity)
        label = self._window._record_runtime_label
        style = "color: #FFB300;" if overwritten else ""
        if label.styleSheet() != style:
            label.setStyleSheet(style)
        label.setText(f"录制: {minutes:02d}:{seconds:02d} | FPS: {avg_fps:.2f} | 覆盖 {overwritten}")

    def handle_unsaved_batches_on_close(self) -> bool:
        if self._window._recording:
            self.stop_recording_and_store_batch(warn_empty=False)
        if not self._window._record_batches:
            return True
        buttons = QMessageBox.StandardButton
        choice = QMessageBox.question(
            self._window, "未导出录制数据",
            "是否导出全部暂存批次？选“否”将丢弃数据，取消则留在窗口。",
            buttons.Yes | buttons.No | buttons.Cancel, buttons.Yes,
        )
        if choice == buttons.Yes:
            return self.export_batches(force_all=True)
        return choice == buttons.No
