from __future__ import annotations

from collections import deque
from threading import Lock
from typing import Callable


class CaptureBuffer:
    """接收线程先记录原始帧，再替换预览槽。锁内不滤波、不碰界面、不做文件 I/O。"""

    def __init__(self) -> None:
        self._lock = Lock()
        self._sink: Callable[[list[int], int, float], None] | None = None
        self._latest: tuple[int, float, list[int]] | None = None
        self._record: deque[tuple[int, float, list[int]]] | None = None
        self._written = 0
        self._merged = 0

    def start(self, target: deque[tuple[int, float, list[int]]]) -> None:
        with self._lock:
            self._record = target
            self._written = 0

    def stop(self) -> int:
        """解除写入后，调用者才能取走这一批数据。"""
        with self._lock:
            self._record = None
            return self._written

    def set_sink(self, sink: Callable[[list[int], int, float], None] | None) -> None:
        """Attach a non-blocking queue producer. Detaching waits for any in-flight push."""
        with self._lock:
            if sink is not None and self._sink is not None:
                raise ValueError("已有实验正在采集")
            self._sink = sink

    def push(self, payload: list[int], frame_no: int, timestamp: float) -> None:
        frame = (frame_no, timestamp, payload.copy())
        with self._lock:
            if self._sink is not None:
                self._sink(frame[2], frame_no, timestamp)
            if self._record is not None:
                self._record.append(frame)
                self._written += 1
            if self._latest is not None:
                self._merged += 1
            self._latest = frame

    @property
    def written(self) -> int:
        with self._lock:
            return self._written

    def reset_preview(self) -> None:
        with self._lock:
            self._latest = None
            self._merged = 0

    def poll(self, paused: bool) -> tuple[tuple[int, float, list[int]] | None, int, int]:
        with self._lock:
            frame = None if paused else self._latest
            if not paused:
                self._latest = None
            return frame, self._merged, self._written
