from __future__ import annotations

import csv
import math
import os
import queue
import threading
import time
from pathlib import Path

from core.csv_io import V2_HEADER, safe_label


class LiveSpool:
    """Write a bounded stream of raw frames without doing disk I/O in push.

    Once a frame is rejected, subsequent frames are rejected too. ``dropped``
    counts rejected frames, including queued frames lost to a writer failure;
    ``written`` counts rows handed to the file, before durability is assured.
    A successful close flushes and fsyncs all accepted rows.
    """

    def __init__(self, path: Path, scene: str, *, capacity: int = 4096) -> None:
        if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 1:
            raise ValueError("capacity must be a positive integer")
        self._scene = safe_label(scene)
        self._queue: queue.Queue[tuple[int, float, tuple[int, ...]]] = queue.Queue(capacity)
        self._lock = threading.Lock()
        self._written = 0
        self._dropped = 0
        self._failure: OSError | ValueError | None = None
        self._closing = False
        self._latest: tuple[int, ...] | None = None
        self._stream = Path(path).open("x", encoding="utf-8-sig", newline="")
        self._thread = threading.Thread(target=self._run, name="dataset-spool", daemon=True)
        try:
            self._thread.start()
        except BaseException:
            self._stream.close()
            raise

    @property
    def latest(self) -> tuple[int, ...] | None:
        with self._lock:
            return self._latest

    @property
    def written(self) -> int:
        with self._lock:
            return self._written

    @property
    def dropped(self) -> int:
        with self._lock:
            return self._dropped

    @property
    def error(self) -> str:
        with self._lock:
            return str(self._failure) if self._failure is not None else ""

    def push(self, payload: list[int], frame_no: int, timestamp: float) -> None:
        with self._lock:
            if self._closing or self._failure is not None:
                self._dropped += 1
                return
            try:
                pixels = tuple(payload)
                if (len(pixels) != 128 or any(type(value) is not int or not 0 <= value <= 255
                                               for value in pixels)):
                    raise ValueError("payload must contain 128 integers in range 0..255")
                if type(frame_no) is not int or frame_no < 1:
                    raise ValueError("frame_no must be a positive integer")
                if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)) or not math.isfinite(timestamp):
                    raise ValueError("timestamp must be finite")
                self._queue.put_nowait((frame_no, timestamp, pixels))
                self._latest = pixels
            except queue.Full:
                self._dropped += 1
                self._failure = ValueError("dataset spool queue is full; recording is incomplete")
            except Exception as exc:
                self._dropped += 1
                self._failure = ValueError(f"invalid frame: {exc}")

    def close(self) -> None:
        with self._lock:
            self._closing = True
        self._thread.join()
        with self._lock:
            failure = self._failure
        if failure is not None:
            raise type(failure)(str(failure)) from failure

    def _run(self) -> None:
        try:
            writer = csv.writer(self._stream)
            writer.writerow([*V2_HEADER, "数据来源", "批次覆盖帧数", "场景标签"])
            last_flush = time.monotonic()
            while True:
                try:
                    frame, timestamp, pixels = self._queue.get(timeout=0.2)
                except queue.Empty:
                    with self._lock:
                        # A producer may enqueue between the timeout and this lock.
                        if self._closing and self._queue.empty():
                            break
                    self._stream.flush()
                    last_flush = time.monotonic()
                    continue
                try:
                    writer.writerow(["v2", 1, frame, f"{timestamp:.6f}", *pixels, "raw", 0, self._scene])
                except Exception:
                    with self._lock:
                        self._dropped += 1
                    raise
                with self._lock:
                    self._written += 1
                # Flush during sustained traffic as well as idle periods.
                if self._written % 128 == 0 or time.monotonic() - last_flush >= 0.2:
                    self._stream.flush()
                    last_flush = time.monotonic()
            self._stream.flush()
            os.fsync(self._stream.fileno())
        except Exception as exc:
            with self._lock:
                if self._failure is None:
                    self._failure = exc if isinstance(exc, (OSError, ValueError)) else OSError(str(exc))
                while True:
                    try:
                        self._queue.get_nowait()
                        self._dropped += 1
                    except queue.Empty:
                        break
        finally:
            try:
                self._stream.close()
            except Exception as exc:
                with self._lock:
                    if self._failure is None:
                        self._failure = exc if isinstance(exc, (OSError, ValueError)) else OSError(str(exc))
