"""Live acquisition uses a recoverable spool; only complete runs are published automatically."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from core.capture import CaptureBuffer
from core.csv_io import CsvCancelled
from core.dataset_store import Cancel, archive, metadata, staging, write_json
from core.dataset_stream import LiveSpool


class LiveSession:
    def __init__(self, root: Path, capture: CaptureBuffer, meta: dict) -> None:
        self.root = root
        self.meta = metadata(**meta)
        self.capture = capture
        self.folder = root / "pending" / uuid.uuid4().hex
        self.folder.mkdir(parents=True)
        self.source = self.folder / "live.ccdpart"
        write_json(self.folder / "session.json", self.meta)
        # Keep one physical line per live record so recovery can discard only a torn tail.
        self.writer = LiveSpool(self.source, " ".join(self.meta["name"].splitlines()))
        self.attached = False
        try:
            self.capture.set_sink(self.writer.push)
            self.attached = True
        except Exception:
            self.writer.close()
            raise

    def detach(self) -> None:
        if self.attached:
            self.capture.set_sink(None)
            self.attached = False

    def finish(self, *, interrupted: bool = False, acquisition: dict | None = None,
               cancelled: Cancel = lambda: False) -> dict:
        self.detach()
        try:
            self.writer.close()
        except (ValueError, OSError) as exc:
            raise ValueError(f"未完整写入，拒绝 {self.writer.dropped} 帧。保留 {self.folder}：{exc}") from exc
        if not self.writer.written:
            self._cleanup()
            raise ValueError("未收到原始帧，没有建立实验")
        if interrupted:
            raise ValueError(f"串口已中断，未自动入库。请检查后选择恢复：{self.folder}")
        result = archive(self.root, self.source, self.meta, origin="live",
                         acquisition=acquisition, cancelled=cancelled)
        self._cleanup()
        return result

    def _cleanup(self) -> None:
        self.source.unlink()
        (self.folder / "session.json").unlink()
        self.folder.rmdir()


def recover(root: Path, source: Path, *, cancelled: Cancel = lambda: False) -> dict:
    """Recover complete live lines only. Keep the original pending bytes as evidence."""
    if source.name != "live.ccdpart" or source.resolve().parent.parent != (root / "pending").resolve():
        raise ValueError("请选择当前数据集 pending 子目录中的 live.ccdpart")
    meta = metadata(**json.loads((source.parent / "session.json").read_text(encoding="utf-8")))
    meta["name"] = "[中断恢复] " + meta["name"][:1000]
    if meta["split"] == "test":
        meta["split"] = "dev"
    with staging(root / "pending") as temp:
        prefix = temp / "complete.csv"
        with source.open("rb") as src, prefix.open("xb") as dst:
            for line in src:
                if cancelled():
                    raise CsvCancelled()
                if line.endswith(b"\n"):
                    dst.write(line)
        return archive(root, prefix, meta, origin="recovered", cancelled=cancelled)
