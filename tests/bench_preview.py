"""离线检查 300 行前后的重绘耗时，不测串口吞吐，不按机器速度判定测试成败。"""
from __future__ import annotations

import os
import statistics
import sys
import time
from pathlib import Path
from unittest.mock import patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PySide6.QtWidgets import QApplication

from comm.serial_manager import SerialManager
from ui.main_window import MainWindow


def main() -> None:
    app = QApplication([])
    durations = []
    with patch.object(SerialManager, "scan_ports", return_value=["COM_TEST"]):
        window = MainWindow()
        window.show()
        app.processEvents()
        window._port_slow_refresh_timer.stop()
        window.set_connection_state(True, "状态: 已连接 COM_TEST @ 115200")
        try:
            for k in range(380):
                center = k % 38 + 38
                values = [22 + (i + k) % 8 + 180 * int(abs(i - center) < 7) for i in range(128)]
                start = time.perf_counter()
                window._on_data_received(values, k + 1, 1700000000 + k * 0.05)
                app.processEvents()
                durations.append(1000 * (time.perf_counter() - start))
            for begin, end in ((50, 100), (330, 380)):
                median = statistics.median(durations[begin:end])
                print(f"frames {begin + 1}-{end}: median {median:.2f} ms")
            print(f"window: {window.width()} x {window.height()}")
        finally:
            window.close()
            app.processEvents()


if __name__ == "__main__":
    main()
