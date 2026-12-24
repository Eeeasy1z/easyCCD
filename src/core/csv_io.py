from __future__ import annotations

import csv
import gzip
import math
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable, Iterable, Iterator, TextIO


@dataclass
class RecordingBatch:
    started_at: float
    ended_at: float
    frames: list[tuple[int, float, list[int]]]
    overwritten: int = 0
    scene: str = ""


V2_HEADER = ["schema_version", "批次", "帧号", "时间戳", *[f"像素{i}" for i in range(128)]]


class CsvRowError(ValueError):
    def __init__(self, line_number: int, message: str) -> None:
        self.line_number = line_number
        super().__init__(f"CSV line {line_number}: {message}")


class CsvCancelled(Exception):
    """A file operation was cancelled before it committed."""


@dataclass(frozen=True)
class CsvRecord:
    line_number: int
    version: str
    batch: int | None
    frame_number: int
    timestamp: float
    pixels: tuple[int, ...]
    raw_source: str | None = None
    overwritten: int | None = None
    scene: str | None = None


def iter_csv_records(path: str | Path, *, skip_invalid: bool = False, require_raw: bool = False,
                     cancelled: Callable[[], bool] | None = None) -> Iterator[CsvRecord]:
    """Stream records in file order. line_number is the physical ending CSV line.

    Missing legacy metadata is None; malformed rows raise CsvRowError unless
    skip_invalid is true. CSV syntax and decoding failures are never suppressed.
    """
    opener = gzip.open if Path(path).suffix.lower() == ".gz" else open
    with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        has_schema = len(header) >= 3 and header[0] == "schema_version"
        columns = {name: i for i, name in enumerate(header)}
        if require_raw and (header[:132] != V2_HEADER or "数据来源" not in columns or len(columns) != len(header)):
            raise CsvRowError(1, "需要 EasyCCD v2 原始帧及数据来源列；普通回放仍可打开旧文件")
        for row in reader:
            if cancelled and cancelled():
                raise CsvCancelled()
            if not row:
                continue
            try:
                version = row[0].strip() if has_schema else "legacy"
                if version == "v2":
                    batch, frame, timestamp, start = int(row[1]), int(row[2]), float(row[3]), 4
                elif version == "v1":
                    batch, frame, timestamp, start = None, int(row[1]), float(row[2]), 3
                elif not has_schema:
                    batch, frame, timestamp, start = None, int(row[0]), float(row[1]), 2
                else:
                    raise ValueError(f"unsupported schema version {version!r}")
                pixels = tuple(int(value) for value in row[start:start + 128])
                if len(pixels) != 128 or not all(0 <= value <= 255 for value in pixels):
                    raise ValueError("expected 128 pixels in range 0..255")
                if not math.isfinite(timestamp):
                    raise ValueError("timestamp must be finite")
                if require_raw and len(row) != len(header):
                    raise ValueError("数据列数与表头不符")

                def optional(name: str) -> str | None:
                    index = columns.get(name)
                    return row[index] if index is not None and index < len(row) else None

                source = optional("数据来源")
                count = optional("批次覆盖帧数")
                scene = optional("场景标签")
                try:
                    overwritten = int(count) if count not in (None, "") else None
                except ValueError:
                    if not skip_invalid:
                        raise
                    overwritten = None
                if require_raw:
                    if version != "v2" or source != "raw" or batch is None or batch < 1 or frame < 1:
                        raise ValueError("需要来源为 raw、批次和帧号为正整数的 v2 数据")
                    if overwritten is not None and overwritten < 0:
                        raise ValueError("覆盖数不能为负")
                yield CsvRecord(reader.line_num, version, batch, frame, timestamp, pixels,
                                source, overwritten, scene)
            except (ValueError, IndexError) as exc:
                if not skip_invalid:
                    raise CsvRowError(reader.line_num, str(exc)) from exc


def load_playback(path: str | Path, *, cancelled: Callable[[], bool] | None = None
                  ) -> tuple[list[tuple[int, float, list[int]]], list[int], dict[int, str]]:
    entries = []
    scenes = {}
    for record in iter_csv_records(path, skip_invalid=True, cancelled=cancelled):
        batch = record.batch if record.batch is not None else 0
        if record.scene is not None:
            scenes.setdefault(batch, record.scene[:60])
        entries.append((record.timestamp, batch, record.frame_number, list(record.pixels)))
    entries.sort(key=lambda entry: entry[:3])
    if cancelled and cancelled():
        raise CsvCancelled()
    return ([(frame, timestamp, pixels) for timestamp, _, frame, pixels in entries],
            [batch for _, batch, _, _ in entries], scenes)


@contextmanager
def atomic_csv(path: str | Path, *, cancelled: Callable[[], bool] | None = None) -> Iterator[TextIO]:
    """Write in the destination directory; never replace the old file on cancel or failure."""
    target = Path(path)
    temp_path = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=target.parent, newline="", encoding="utf-8-sig", delete=False) as stream:
            temp_path = Path(stream.name)
            yield stream
        if cancelled and cancelled():
            raise CsvCancelled()
        temp_path.replace(target)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def safe_label(scene: str) -> str:
    return "'" + scene if scene.lstrip().startswith(("=", "+", "-", "@")) else scene


def export_batches_atomic(path: str | Path, batches: Iterable[tuple[int, RecordingBatch]], *,
                          cancelled: Callable[[], bool] | None = None) -> None:
    with atomic_csv(path, cancelled=cancelled) as stream:
        writer = csv.writer(stream)
        writer.writerow([*V2_HEADER, "数据来源", "批次覆盖帧数", "场景标签"])
        for batch_index, batch in batches:
            scene = safe_label(batch.scene)
            for frame, timestamp, pixels in batch.frames:
                if cancelled and cancelled():
                    raise CsvCancelled()
                writer.writerow(["v2", batch_index, frame, f"{timestamp:.6f}", *pixels,
                                 "raw", batch.overwritten, scene])
