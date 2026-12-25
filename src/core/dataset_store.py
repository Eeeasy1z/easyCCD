"""Portable experiment directories. Only completed, verified runs appear in the catalog."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator

from core.csv_io import CsvCancelled, CsvRowError, iter_csv_records

Cancel = Callable[[], bool]
SPLITS = ("dev", "test", "demo")
SCHEMA = "easyccd-run-1"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_json(path: Path, data: object) -> None:
    temporary = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def staging(parent: Path) -> Iterator[Path]:
    """Build in a private sibling. Caller renames the leaf only on success."""
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix=".staging-") as folder:
        leaf = Path(folder) / "data"
        leaf.mkdir()
        yield leaf


def metadata(name: str, *, route: str = "", light: str = "", firmware: str = "",
             note: str = "", split: str = "dev") -> dict:
    fields = dict(name=name, route=route, light=light, firmware=firmware, note=note, split=split)
    if not all(isinstance(v, str) and len(v) <= 1024 for v in fields.values()):
        raise ValueError("实验字段须为不超过 1024 字的文本")
    if not name.strip() or split not in SPLITS:
        raise ValueError("请填写实验名称并选择 dev / test / demo 分组")
    return {k: v.strip() for k, v in fields.items()}


def run_dir(root: Path, key: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{16}", key):
        raise ValueError("实验编号应为 16 位小写十六进制")
    folder = root / "runs" / key
    if folder.is_symlink() or folder.resolve().parent != (root / "runs").resolve():
        raise ValueError("实验目录不可重定向")
    return folder


def read_run(root: Path, key: str) -> dict:
    folder = run_dir(root, key)
    item = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    if (not isinstance(item, dict) or item.get("schema") != SCHEMA or item.get("id") != key
            or not isinstance(item.get("sha256"), str) or item["sha256"][:16] != key
            or not all(isinstance(item.get(k), str) for k in ("created", "name", "route", "light", "firmware", "note"))
            or item.get("split") not in SPLITS or not isinstance(item.get("segments"), list)
            or not all(type(item.get(k)) is int for k in ("frames", "overwritten", "gaps", "bytes"))):
        raise ValueError(f"实验清单格式不正确：{key}")
    return item


def catalog(root: Path, *, warnings: list[str] | None = None) -> list[dict]:
    """Browsing can isolate malformed manifests. Batch commands fail closed by default."""
    runs = []
    for path in (root / "runs").glob("*"):
        if path.name.startswith(".") or not path.is_dir():
            continue
        try:
            runs.append(read_run(root, path.name))
        except (OSError, ValueError) as exc:
            if warnings is None:
                raise
            warnings.append(f"{path.name}: {exc}")
    return sorted(runs, key=lambda item: (item["created"], item["id"]), reverse=True)


def inspect_frames(path: Path, cancelled: Cancel, preview=None) -> dict:
    """One row key is (batch, frame). Split only on actual file boundaries, never PC time."""
    segments = []
    counts = {}
    frames = gaps = clipped = 0
    for row in iter_csv_records(path, require_raw=True, cancelled=cancelled):
        batch, frame = row.batch, row.frame_number
        if not segments or batch != segments[-1][0]:
            if batch in counts:
                raise CsvRowError(row.line_number, "批次重复出现，请拆分为独立实验")
            counts[batch] = row.overwritten
            segments.append([batch, frame, frame])
        else:
            previous = segments[-1][2]
            if frame <= previous or row.overwritten != counts[batch]:
                raise CsvRowError(row.line_number, "同批帧号重复、倒退或批次覆盖数不一致")
            if frame > previous + 1:
                gaps += frame - previous - 1
                segments.append([batch, frame, frame])
            else:
                segments[-1][2] = frame
        frames += 1
        clipped += row.pixels.count(0) + row.pixels.count(255)
        if preview is not None:
            preview.write(bytes(row.pixels))
    if not frames:
        raise ValueError("实验中没有原始帧")
    return {"frames": frames, "gaps": gaps, "segments": segments, "batches": len(counts),
            "overwritten": sum(v or 0 for v in counts.values()), "unknown_overwrites": None in counts.values(),
            "rail_pixels": clipped}


def _copy_digest(reader, writer, cancelled: Cancel) -> str:
    digest = hashlib.sha256()
    while True:
        if cancelled():
            raise CsvCancelled()
        block = reader.read(256 * 1024)
        if not block:
            return digest.hexdigest()
        digest.update(block)
        if writer is not None:
            writer.write(block)


def archive(root: Path, source: Path, meta: dict, *, origin: str = "import",
            acquisition: dict | None = None, cancelled: Cancel = lambda: False) -> dict:
    """Archive the exact input bytes. Never mutate, filter or remove the caller's CSV."""
    fields = metadata(**meta)
    with staging(root / "runs") as temp:
        raw = temp / "raw.csv.gz"
        with source.open("rb") as incoming, gzip.open(raw, "wb", compresslevel=3) as packed:
            digest = _copy_digest(incoming, packed, cancelled)
        key = digest[:16]
        target = run_dir(root, key)
        if target.exists():
            raise ValueError(f"原始文件已入库或编号冲突：{key}。未覆盖已有实验。")
        quality = inspect_frames(raw, cancelled)
        item = dict(schema=SCHEMA, id=key, created=utc_now(), sha256=digest, bytes=raw.stat().st_size,
                    origin=origin, acquisition=acquisition, **fields, **quality)
        write_json(temp / "manifest.json", item)
        write_json(temp / "labels.json", [])
        if cancelled():
            raise CsvCancelled()
        temp.rename(target)
    return item


def verify(root: Path, key: str, *, cancelled: Cancel = lambda: False, preview=None) -> dict:
    item = read_run(root, key)
    path = run_dir(root, key) / "raw.csv.gz"
    with gzip.open(path, "rb") as stream:
        if _copy_digest(stream, None, cancelled) != item["sha256"]:
            raise ValueError(f"{key} 原始数据校验失败，请从备份恢复")
    for field, value in inspect_frames(path, cancelled, preview).items():
        if value != item.get(field):
            raise ValueError(f"{key} 清单与数据不符：{field}")
    return item


def extract(root: Path, key: str, target: Path, *, cancelled: Cancel = lambda: False) -> None:
    """Publish an exact, verified copy, without replacing existing data."""
    item = read_run(root, key)
    if target.suffix.lower() != ".csv" or target.exists():
        raise ValueError("请另选不存在的 .csv 文件")
    with staging(target.parent) as folder:
        temp = folder / "export.csv"
        with gzip.open(run_dir(root, key) / "raw.csv.gz", "rb") as src, temp.open("xb") as dst:
            if _copy_digest(src, dst, cancelled) != item["sha256"]:
                raise ValueError("原始数据校验失败，未导出")
        if target.exists() or cancelled():
            raise CsvCancelled()
        temp.rename(target)
