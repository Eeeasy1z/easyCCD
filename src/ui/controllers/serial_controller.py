from __future__ import annotations

import threading
from datetime import datetime

from comm.serial_manager import SerialManager


class SerialController:
    def __init__(self, window) -> None:
        self._window = window
        self._port_fast_refresh_active = False
        self._connecting = False
        self._connect_attempt_id = 0
        self._disconnect_attempt_id = 0
        self._shutting_down = False
        self._scanning = False
        self._last_stats: tuple[int, ...] | None = None

    def _set_connecting_ui(self, connecting: bool, status_text: str | None = None) -> None:
        self._connecting = connecting
        self._window.set_connect_button_enabled(not connecting)
        self._window._port_combo.setEnabled(not connecting and not self._window._connected)
        self._window._baud_combo.setEnabled(not connecting and not self._window._connected)
        if status_text is not None:
            self._window.set_status_text(status_text)

    def _set_disconnected_ui(self, status_text: str = "状态: 未连接") -> None:
        self._window.set_connection_state(False, status_text)

    def _set_connected_ui(self, port: str, baudrate: int) -> None:
        self._window.set_connection_state(True, f"状态: 已连接 {port} @ {baudrate}")
        self._window._port_combo.setEnabled(False)
        self._window._baud_combo.setEnabled(False)

    def prepare_shutdown(self) -> None:
        self._shutting_down = True

    def refresh_ports(self) -> None:
        if self._scanning or self._shutting_down or self._connecting or self._window._connected:
            return
        self._scanning = True
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self) -> None:
        try:
            ports = self._window._serial_manager.scan_ports()
        except OSError:
            ports = []
        if not self._shutting_down:
            self._window._bridge.ports_ready.emit(ports)

    def apply_ports(self, ports: list[str]) -> None:
        self._scanning = False
        if self._shutting_down or self._connecting or self._window._connected:
            return
        current = self._window._port_combo.currentText()

        old_ports = [self._window._port_combo.itemText(i) for i in range(self._window._port_combo.count())]
        next_ports = ports or ["<无可用串口>"]
        if old_ports == next_ports:
            return

        self._window._port_combo.blockSignals(True)
        self._window._port_combo.clear()
        if ports:
            self._window._port_combo.addItems(ports)
            if current in ports:
                self._window._port_combo.setCurrentText(current)
        else:
            self._window._port_combo.addItem("<无可用串口>")
        self._window._port_combo.blockSignals(False)

    def on_port_combo_popup(self) -> None:
        self.refresh_ports()
        self._port_fast_refresh_active = True
        self._window._port_fast_refresh_timer.start()

    def on_port_combo_hide(self) -> None:
        self._port_fast_refresh_active = False
        self._window._port_fast_refresh_timer.stop()

    def on_port_fast_tick(self) -> None:
        if not self._port_fast_refresh_active:
            self._window._port_fast_refresh_timer.stop()
            return
        self.refresh_ports()

    def on_port_slow_tick(self) -> None:
        self.refresh_ports()

    def on_connect_timeout(self) -> None:
        if not self._connecting:
            return
        # 超时的 open 可能稍后才返回。新尝试使用独立实例，旧线程只能关闭自己的端口。
        self._cancel_open()
        self._set_disconnected_ui("状态: 连接超时，请检查COM口或设备占用")

    def _cancel_open(self) -> None:
        self._connect_attempt_id += 1
        self._window._connect_watchdog_timer.stop()
        self._close_serial_async()
        self._window._serial_manager = SerialManager()
        self._set_connecting_ui(False)

    def prepare_playback(self) -> None:
        if self._connecting:
            self._cancel_open()
        if self._window._connected:
            self.disconnect_serial()
            self._window.set_status_text("状态: 已断开串口，开始回放")

    def toggle_connection(self) -> None:
        if self._connecting:
            return
        if self._window._connected:
            self.disconnect_serial()
            return
        self.connect_serial()

    def connect_serial(self) -> None:
        if self._shutting_down:
            return
        port = self._window._port_combo.currentText().strip()
        if not port or port.startswith("<"):
            self._window.set_status_text("状态: 无可用串口")
            return

        baudrate = int(self._window._baud_combo.currentText())
        self._connect_attempt_id += 1
        attempt_id = self._connect_attempt_id
        self._set_connecting_ui(True, f"状态: 正在连接 {port} ...")
        self._window._connect_watchdog_timer.start()

        self._window._playback_controller._stop_playback_ui()
        manager = self._window._serial_manager
        worker = threading.Thread(target=self._connect_worker, args=(manager, port, baudrate, attempt_id), daemon=True)
        worker.start()

    def _connect_worker(self, manager: SerialManager, port: str, baudrate: int, attempt_id: int) -> None:
        message = ""
        try:
            manager.open(port, baudrate)
        except Exception as exc:
            message = str(exc) or type(exc).__name__
        if self._shutting_down or attempt_id != self._connect_attempt_id:
            manager.close()
            return
        self._window._bridge.connect_result.emit(not message, message, port, baudrate, attempt_id)

    def on_connect_result(self, success: bool, message: str, port: str, baudrate: int, attempt_id: int) -> None:
        if attempt_id != self._connect_attempt_id or self._shutting_down:
            return

        self._window._connect_watchdog_timer.stop()
        self._set_connecting_ui(False)

        if not success:
            self._set_disconnected_ui(f"状态: 连接失败 ({message})")
            return

        self._window._capture.reset_preview()
        self._last_stats = None
        manager = self._window._serial_manager
        manager.register_callback(self.on_serial_payload)
        manager.register_error_callback(lambda msg: self._window._bridge.receive_error.emit(attempt_id, msg))
        try:
            manager.start_receiving()
        except RuntimeError as exc:
            self.disconnect_serial()
            self._window.set_status_text(f"状态: 接收启动失败 ({exc})")
            return
        self._window._playback_controller._stop_playback_ui()
        self._set_connected_ui(port, baudrate)

    def on_receive_error(self, attempt_id: int, message: str) -> None:
        if self._shutting_down or attempt_id != self._connect_attempt_id or not self._window._connected:
            return
        self.disconnect_serial()
        self._window.set_status_text(f"状态: 串口中断 ({message})")

    def _close_serial_async(self, attempt_id: int | None = None) -> None:
        manager = self._window._serial_manager

        def closer() -> None:
            ok = True
            try:
                manager.close()
            except Exception:
                ok = False
            if attempt_id is not None and not self._shutting_down:
                self._window._bridge.disconnect_result.emit(ok, attempt_id)

        threading.Thread(target=closer, daemon=True).start()

    def disconnect_serial(self, async_mode: bool = True) -> None:
        if self._connecting:
            self._cancel_open()
            return
        if self._window._recording:
            self._window._recording_controller.stop_recording_and_store_batch(warn_empty=False)
        self.preview_tick()
        self._window._capture.reset_preview()
        self._set_disconnected_ui("状态: 未连接")
        self._set_connecting_ui(False)
        self._window._connect_watchdog_timer.stop()

        if async_mode and not self._shutting_down:
            self._disconnect_attempt_id += 1
            attempt_id = self._disconnect_attempt_id
            self._window.set_connect_button_enabled(False)
            self._close_serial_async(attempt_id)
            return

        try:
            self._window._serial_manager.close()
        finally:
            self._window.set_connect_button_enabled(True)

    def on_disconnect_result(self, success: bool, attempt_id: int) -> None:
        if attempt_id != self._disconnect_attempt_id:
            return
        if self._shutting_down:
            return
        self._window.set_connect_button_enabled(True)
        if not success:
            self._window.set_status_text("状态: 断开连接时出现异常，已尝试恢复")

    def on_serial_payload(self, payload: list[int], frame_no: int, timestamp: float) -> None:
        # 串口线程只写采集缓冲，不为每一帧向 Qt 事件队列投递重绘。
        if not self._shutting_down:
            self._window._capture.push(payload, frame_no, timestamp)

    def preview_tick(self) -> None:
        window = self._window
        if self._shutting_down or not window._connected:
            return
        frame, merged, written = window._capture.poll(window._pause_preview.isChecked())
        if frame is not None:
            frame_no, timestamp, payload = frame
            window._on_data_received(payload, frame_no, timestamp)
        _, received, bad = window._serial_manager.get_stats()
        stats = (received, bad, merged, written)
        if self._last_stats != stats:
            self._last_stats = stats
            window._stream_stats.setText(f"预览合并 {merged}")
            window._recording_controller.refresh_stats()
        if window._recording:
            window._recording_controller.update_record_runtime_label()

    def on_data_received(self, payload: list[int], frame_no: int, timestamp: float) -> None:
        if self._shutting_down:
            return
        self._window._raw_stream_widget.append_frame(frame_no, payload, source="串口")
        filtered_payload, stages = self._window._filter_controller.apply_pipeline_with_stages_safe(payload)
        time_text = datetime.fromtimestamp(timestamp).strftime("%H:%M:%S.%f")[:-3]
        self._window.render_frame_views(payload, filtered_payload, frame_no, f"#{frame_no}  {time_text}", stages)
