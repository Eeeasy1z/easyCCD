from __future__ import annotations

import csv
import math
from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QMessageBox


class PlaybackController:
    def __init__(self, window) -> None:
        self._window = window

    def _ensure_playback_without_serial_conflict(self) -> None:
        self._window._serial_controller.prepare_playback()

    def _stop_playback_ui(self) -> None:
        self._window._playback_playing = False
        self._window._playback_timer.stop()
        self._window._play_pause_button.setText("▶")

    def _enable_loaded_playback_controls(self, frame_count: int) -> None:
        self._window._prev_frame_button.setEnabled(True)
        self._window._next_frame_button.setEnabled(True)
        self._window._play_pause_button.setEnabled(True)
        self._window._play_pause_button.setText("▶")
        self._stop_playback_ui()
        self._window._playback_slider.setEnabled(True)
        self._window._playback_slider.blockSignals(True)
        self._window._playback_slider.setMaximum(frame_count - 1)
        self._window._playback_slider.setValue(0)
        self._window._playback_slider.blockSignals(False)

    def load_playback_csv(self) -> None:
        selected_path, _ = QFileDialog.getOpenFileName(
            self._window,
            "加载回放CSV",
            str(self._window._default_record_dir),
            "CSV 文件 (*.csv)",
        )
        if not selected_path:
            return

        path_obj = Path(selected_path)
        self._window._default_record_dir = path_obj.parent

        try:
            with path_obj.open("r", encoding="utf-8-sig", newline="") as csv_file:
                rows = csv.reader(csv_file)
                header = next(rows, [])
                has_schema = len(header) >= 3 and header[0] == "schema_version"
                scene_column = header.index("场景标签") if "场景标签" in header else None
                scenes: dict[int, str] = {}
                required_pixel_cols = 128

                parsed_entries: list[tuple[float, int, int, tuple[int, float, list[int]]]] = []
                for raw in rows:
                    if not raw:
                        continue
                    try:
                        batch_no = 0
                        if has_schema:
                            schema_version = raw[0].strip() if len(raw) > 0 else ""
                            if schema_version == "v2":
                                if len(raw) < 132:
                                    continue
                                batch_no = int(raw[1])
                                frame_no = int(raw[2])
                                timestamp = float(raw[3])
                                pixel_start = 4
                            elif schema_version == "v1":
                                if len(raw) < 131:
                                    continue
                                frame_no = int(raw[1])
                                timestamp = float(raw[2])
                                pixel_start = 3
                            else:
                                continue
                        else:
                            frame_no = int(raw[0])
                            timestamp = float(raw[1]) if len(raw) > 1 else 0.0
                            pixel_start = 2
                        payload = [int(value) for value in raw[pixel_start : pixel_start + required_pixel_cols]]
                    except (ValueError, IndexError):
                        continue

                    if len(payload) < required_pixel_cols:
                        continue
                    if not math.isfinite(timestamp) or not all(0 <= px <= 255 for px in payload):
                        continue
                    if scene_column is not None and scene_column < len(raw):
                        scenes.setdefault(batch_no, raw[scene_column][:60])
                    frame_data = (frame_no, timestamp, payload)
                    parsed_entries.append((timestamp, batch_no, frame_no, frame_data))

        except (OSError, UnicodeError, csv.Error) as exc:
            QMessageBox.critical(self._window, "加载失败", f"读取CSV失败: {exc}")
            return

        parsed_entries.sort(key=lambda item: (item[0], item[1], item[2]))
        parsed_frames = [entry[3] for entry in parsed_entries]
        parsed_batch_ids = [entry[1] for entry in parsed_entries]

        if not parsed_frames:
            QMessageBox.warning(self._window, "提示", "未解析到可回放的数据帧。")
            return

        self._window._playback_frames = parsed_frames
        self._window._playback_batch_ids = parsed_batch_ids
        self._window._playback_scenes = scenes
        self._window._playback_index = 0
        self._enable_loaded_playback_controls(len(parsed_frames))
        self.apply_playback_speed()
        self.show_playback_frame(self._window._playback_index)
        self._window._status_label.setText(f"状态: 已加载回放数据 {len(parsed_frames)} 帧")

    def show_playback_frame(self, index: int) -> None:
        if not self._window._playback_frames:
            return
        if index < 0 or index >= len(self._window._playback_frames):
            return

        self._ensure_playback_without_serial_conflict()
        frame_no, _timestamp, payload = self._window._playback_frames[index]
        batch_id = 0
        if 0 <= index < len(self._window._playback_batch_ids):
            batch_id = self._window._playback_batch_ids[index]
        batch_suffix = f" 批次{batch_id}" if batch_id > 0 else ""
        scene = self._window._playback_scenes.get(batch_id, "")
        if scene:
            batch_suffix += f" · {scene[:16]}" + ("…" if len(scene) > 16 else "")
        filtered_payload, stages = self._window._filter_controller.apply_pipeline_with_stages_safe(payload)
        self._window._playback_index = index
        self._window.render_frame_views(
            payload,
            filtered_payload,
            frame_no,
            stage_curves=stages,
            frame_label=f"帧号: {frame_no}{batch_suffix} (回放 {index + 1}/{len(self._window._playback_frames)})",
        )
        self._window._raw_stream_widget.append_frame(frame_no, payload, source="回放")
        self._window._playback_slider.blockSignals(True)
        self._window._playback_slider.setValue(index)
        self._window._playback_slider.blockSignals(False)

    def show_prev_playback_frame(self) -> None:
        if not self._window._playback_frames:
            return
        if self._window._playback_playing:
            self.toggle_playback()
        next_index = self._window._playback_index - 1
        if next_index < 0:
            next_index = 0
        self.show_playback_frame(next_index)

    def show_next_playback_frame(self) -> None:
        if not self._window._playback_frames:
            return
        if self._window._playback_playing:
            self.toggle_playback()
        next_index = self._window._playback_index + 1
        if next_index >= len(self._window._playback_frames):
            next_index = len(self._window._playback_frames) - 1
        self.show_playback_frame(next_index)

    def apply_playback_speed(self) -> None:
        speed_text = self._window._speed_combo.currentText()
        interval_map = {"0.5x": 200, "1x": 100, "2x": 50}
        interval = interval_map.get(speed_text, 100)
        self._window._playback_timer.setInterval(interval)

    def toggle_playback(self) -> None:
        if not self._window._playback_frames:
            return
        if self._window._playback_playing:
            self._stop_playback_ui()
            return
        self._ensure_playback_without_serial_conflict()
        self._window._playback_playing = True
        self.apply_playback_speed()
        self._window._playback_timer.start()
        self._window._play_pause_button.setText("❚❚")

    def playback_tick(self) -> None:
        if not self._window._playback_frames:
            self._stop_playback_ui()
            return
        next_index = self._window._playback_index + 1
        if next_index >= len(self._window._playback_frames):
            self._stop_playback_ui()
            return
        self.show_playback_frame(next_index)

    def on_playback_slider_changed(self, value: int) -> None:
        if not self._window._playback_frames:
            return
        if self._window._playback_playing:
            self.toggle_playback()
        self.show_playback_frame(value)
