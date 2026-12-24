"""Score firmware replay reports against inclusive, manually labeled frame ranges."""
from __future__ import annotations

import csv
from bisect import bisect_right
from pathlib import Path
from typing import Callable

from core.csv_io import CsvCancelled, atomic_csv, safe_label
from core.firmware_replay import MODES


def validate_labels(labels: list[dict]) -> None:
    """Validate label shapes and reject overlapping ranges within a batch."""
    if not isinstance(labels, list):
        raise ValueError("labels 必须是列表")
    ranges: dict[int, list[tuple[int, int]]] = {}
    for label in labels:
        if not isinstance(label, dict) or not all(k in label for k in ("batch", "start", "end", "peaks", "note")):
            raise ValueError("标注必须包含 batch、start、end、peaks 和 note")
        batch, start, end, peaks, note = (label[k] for k in ("batch", "start", "end", "peaks", "note"))
        if (any(type(value) is not int for value in (batch, start, end, peaks))
                or batch < 1 or start < 1 or end < start or not 0 <= peaks <= 5
                or not isinstance(note, str)):
            raise ValueError("标注批次、帧范围、峰数或备注无效")
        ranges.setdefault(batch, []).append((start, end))
    for intervals in ranges.values():
        intervals.sort()
        if any(right[0] <= left[1] for left, right in zip(intervals, intervals[1:])):
            raise ValueError("同批标注区间重叠")


def score_report(report: Path, labels: list[dict], failures: Path, *,
                 cancelled: Callable[[], bool] = lambda: False) -> dict[str, dict[str, int]]:
    """Stream one analyze CSV; count all-frame zeros and score only labeled frames.

    Peak count 5 represents five or more. On error or cancellation the previous
    failures file is preserved. Missing or duplicate labeled frames are errors.
    """
    validate_labels(labels)
    report, failures = Path(report), Path(failures)
    if failures.is_symlink() or failures.resolve() == report.resolve():
        raise ValueError("差异 CSV 不能覆盖报告或使用符号链接")
    by_batch: dict[int, list[tuple[int, int, int, dict]]] = {}
    for index, label in enumerate(labels):
        by_batch.setdefault(label["batch"], []).append((label["start"], label["end"], index, label))
    for ranges in by_batch.values():
        ranges.sort(key=lambda item: item[0])
    starts = {batch: [item[0] for item in ranges] for batch, ranges in by_batch.items()}
    seen = [0] * len(labels)
    stats = {mode: dict.fromkeys(("total", "labeled", "correct", "miss", "false_positive", "wrong_count", "zero"), 0)
             for mode in MODES}
    required = ["源行", "批次", "帧号", *(f"{mode}_峰数" for mode in MODES),
                *(f"{mode}_峰区间" for mode in MODES)]
    if cancelled():
        raise CsvCancelled()
    completed_batches: set[int] = set()
    previous_batch = previous_frame = None
    with report.open(encoding="utf-8-sig", newline="") as source, atomic_csv(failures, cancelled=cancelled) as output:
        reader = csv.DictReader(source, strict=True)
        header = reader.fieldnames
        if not header or len(header) != len(set(header)) or any(name not in header for name in required):
            raise ValueError("报告表头无效或缺少三档数据")
        writer = csv.writer(output)
        writer.writerow(["源行", "批次", "帧号", "档位", "实际峰数", "期望峰数", "差异类型", "实际峰区间", "标注起始帧", "标注结束帧", "备注"])
        for row in reader:
            if cancelled():
                raise CsvCancelled()
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"报告第 {reader.line_num} 行列数无效")
            try:
                source_line, batch, frame = (int(row[name]) for name in ("源行", "批次", "帧号"))
                counts = {mode: int(row[f"{mode}_峰数"]) for mode in MODES}
            except ValueError as exc:
                raise ValueError(f"报告第 {reader.line_num} 行数字无效") from exc
            if min(source_line, batch, frame) < 1 or any(not 0 <= count <= 5 for count in counts.values()):
                raise ValueError(f"报告第 {reader.line_num} 行数据越界")
            if batch != previous_batch:
                if batch in completed_batches:
                    raise ValueError(f"批次不连续：{batch}")
                if previous_batch is not None:
                    completed_batches.add(previous_batch)
            elif frame <= previous_frame:
                raise ValueError(f"同批帧号重复或倒退：批次 {batch} 帧 {frame}")
            previous_batch, previous_frame = batch, frame
            ranges = by_batch.get(batch, [])
            pos = bisect_right(starts.get(batch, []), frame) - 1
            match = ranges[pos] if pos >= 0 and frame <= ranges[pos][1] else None
            if match:
                start, end, index, label = match
                seen[index] += 1
            for mode, actual in counts.items():
                stat = stats[mode]
                stat["total"] += 1
                stat["zero"] += actual == 0
                if not match:
                    continue
                expected = label["peaks"]
                stat["labeled"] += 1
                if actual == expected:
                    stat["correct"] += 1
                    continue
                kind = "miss" if actual == 0 else "false_positive" if expected == 0 else "wrong_count"
                stat[kind] += 1
                writer.writerow([source_line, batch, frame, mode, actual, expected, kind,
                                 safe_label(row[f"{mode}_峰区间"]), start, end, safe_label(label["note"])])
        for index, label in enumerate(labels):
            if seen[index] != label["end"] - label["start"] + 1:
                raise ValueError(f"标注区间存在缺失帧：批次 {label['batch']}，帧 {label['start']}..{label['end']}")
    return stats
