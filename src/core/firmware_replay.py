"""Run the trusted host build of the robot detector, never Qt's preview filters."""
from __future__ import annotations

import csv
import re
import subprocess
import time
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryFile
from typing import BinaryIO, Callable, TextIO

from core.csv_io import CsvCancelled, CsvRowError, atomic_csv, iter_csv_records, safe_label

MODES = ("default", "low", "high")
FIELDS = ("峰数", "中心误差px", "双峰内距px", "宽度符合", "峰区间")


@dataclass
class ModeStats:
    zero: int = 0
    single: int = 0
    double: int = 0
    multiple: int = 0
    longest_zero: int = 0
    _run: int = 0

    def observe(self, count: int, reset: bool) -> None:
        self._run = 0 if reset else self._run
        if count == 0:
            self.zero += 1
            self._run += 1
            self.longest_zero = max(self.longest_zero, self._run)
        else:
            self._run = 0
            if count == 1:
                self.single += 1
            elif count == 2:
                self.double += 1
            else:
                self.multiple += 1


@dataclass
class ReplaySummary:
    revision: str
    normalized: bool
    width_filter: bool
    frames: int
    segments: int
    changed: int
    stats: dict[str, ModeStats]

    def describe(self) -> str:
        lines = [f"{self.frames} 帧 / {self.segments} 个连续片段 · {self.changed} 帧峰区间有差异",
                 f"机器人源码 {self.revision} · 归一化 {int(self.normalized)} · 峰宽过滤 {int(self.width_filter)}"]
        for name, s in self.stats.items():
            lines.append(f"{name}: 零峰 {s.zero} / 单峰 {s.single} / 双峰 {s.double} / 多峰 {s.multiple}"
                         f" · 最长连续零峰 {s.longest_zero} 帧")
        if self.normalized:
            lines.append("已启用归一化，固件不切换绝对梯度档位。")
        lines.append("零峰不一定是丢线。没有人工真值，不计算识别准确率。")
        return "\n".join(lines)


def _prepare(source: Path, frames: BinaryIO, metadata: TextIO, cancelled: Callable[[], bool]) -> tuple[int, int]:
    # 只读一次输入，三个档位复用同一份快照。按文件顺序，而不是按 PC 墙钟排序。
    writer = csv.writer(metadata)
    count = segments = 0
    previous = None
    for row in iter_csv_records(source, require_raw=True, cancelled=cancelled):
        if previous is None or row.batch != previous.batch:
            boundary = "batch"
        elif row.frame_number <= previous.frame_number:
            raise CsvRowError(row.line_number, "同批帧号重复或倒退，不能推断历史顺序")
        elif row.frame_number != previous.frame_number + 1:
            boundary = "gap"
        else:
            boundary = ""
        segments += bool(boundary)
        count += 1
        frames.write((b"R" if boundary else b"C") + bytes(row.pixels).hex().encode("ascii") + b"\n")
        writer.writerow([row.line_number, row.batch, row.frame_number, f"{row.timestamp:.6f}",
                         safe_label(row.scene or ""), row.overwritten, boundary])
        previous = row
    if not count:
        raise ValueError("没有可分析的原始数据帧")
    metadata.seek(0)
    return count, segments


def _run(engine: Path, mode: str, frames: BinaryIO, result: TextIO,
         cancelled: Callable[[], bool]) -> tuple[str, bool, bool]:
    # Regular files avoid deadlocks on full pipes, and keep memory bounded for long runs.
    frames.seek(0)
    with TemporaryFile() as errors, subprocess.Popen(
        [str(engine), mode], stdin=frames, stdout=result, stderr=errors,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ) as worker:
        deadline = time.monotonic() + 120
        try:
            while worker.poll() is None:
                if cancelled():
                    raise CsvCancelled()
                if time.monotonic() >= deadline:
                    raise ValueError(f"{mode} 回放超过 120 秒，请检查回放器或分批分析")
                try:
                    worker.wait(timeout=0.05)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait()
        if worker.returncode:
            errors.seek(0)
            reason = errors.read(300).decode("utf-8", "replace").strip()
            raise ValueError(f"{mode} 回放失败 ({worker.returncode}): {reason}")
    result.seek(0)
    header = result.readline(128).strip().split(",")
    if (len(header) != 5 or header[0] != "CCD-REPLAY-1" or header[2] != mode
            or not re.fullmatch(r"[a-f0-9]{7,64}(-dirty)?|unknown", header[1])
            or any(value not in ("0", "1") for value in header[3:])):
        raise ValueError("回放器版本或输出格式不匹配，请重新构建 ccd_replay")
    return header[1], header[3] == "1", header[4] == "1"


def _read_result(stream: TextIO, index: int) -> list[str]:
    data = stream.readline(256).rstrip("\r\n").split(",")
    if len(data) != 6 or data[0] != str(index) or data[1] not in ("0", "1", "2", "3", "4", "5"):
        raise ValueError(f"回放器输出缺失或顺序错误：第 {index} 帧")
    _, count, center, gap, width, spans = data
    edges = spans.split(";") if spans else []
    if len(edges) != int(count) or any(not re.fullmatch(r"\d{1,3}:\d{1,3}", edge) for edge in edges):
        raise ValueError(f"第 {index} 帧峰区间无效")
    previous_end = -1
    for edge in edges:
        left, right = map(int, edge.split(":"))
        if not previous_end < left < right < 128:
            raise ValueError(f"第 {index} 帧峰区间越界或重叠")
        previous_end = right
    if count in ("1", "2"):
        if not re.fullmatch(r"-?\d+\.\d", center) or width not in ("0", "1"):
            raise ValueError(f"第 {index} 帧几何量无效")
    elif center or width:
        raise ValueError(f"第 {index} 帧不应包含中心或峰宽判断")
    if (count == "2" and not gap.isdecimal()) or (count != "2" and gap):
        raise ValueError(f"第 {index} 帧双峰间距无效")
    return data[1:]


def analyze(source: Path, target: Path, engine: Path, *,
            cancelled: Callable[[], bool] = lambda: False) -> ReplaySummary:
    """Create one side-by-side CSV. Only the explicitly selected local engine is invoked."""
    if target.is_symlink():
        raise ValueError("请另选结果 CSV，不要使用符号链接")
    source, target, engine = source.resolve(), target.resolve(), engine.resolve()
    if target.suffix.lower() != ".csv" or target in (source, engine):
        raise ValueError("请另选结果 CSV，不能覆盖输入或回放器")
    if not engine.is_file():
        raise ValueError("未找到本地 ccd_replay，请选择自行编译的可信回放程序")
    with ExitStack() as stack:
        frames = stack.enter_context(TemporaryFile())
        meta = stack.enter_context(TemporaryFile(mode="w+", encoding="utf-8", newline=""))
        count, segments = _prepare(source, frames, meta, cancelled)
        stats = {mode: ModeStats() for mode in MODES}
        results = {}
        versions = set()
        for mode in MODES:
            if cancelled():
                raise CsvCancelled()
            stream = stack.enter_context(TemporaryFile(mode="w+", encoding="ascii", newline=""))
            versions.add(_run(engine, mode, frames, stream, cancelled))
            results[mode] = stream
        if len(versions) != 1:
            raise ValueError("三次运行的源码版本或开关不一致")
        revision, norm, width = versions.pop()
        changed = 0
        with atomic_csv(target, cancelled=cancelled) as output:
            writer = csv.writer(output)
            writer.writerow(["源行", "批次", "帧号", "时间戳", "场景标签", "批次覆盖帧数", "历史重置",
                             "固件源码", "归一化", "峰宽过滤", "峰区间差异",
                             *(f"{mode}_{field}" for mode in MODES for field in FIELDS)])
            for index, row in enumerate(csv.reader(meta), 1):
                if cancelled():
                    raise CsvCancelled()
                values = []
                intervals = set()
                for mode, stream in results.items():
                    fields = _read_result(stream, index)
                    stats[mode].observe(int(fields[0]), bool(row[-1]))
                    intervals.add(fields[-1])
                    values.extend(fields)
                difference = int(len(intervals) > 1)
                changed += difference
                writer.writerow([*row, revision, int(norm), int(width), difference, *values])
            if any(stream.read(1) for stream in results.values()):
                raise ValueError("回放器返回了多余的结果，未保存报告")
        return ReplaySummary(revision, norm, width, count, segments, changed, stats)
