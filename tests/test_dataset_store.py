from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from core.capture import CaptureBuffer
from core.csv_io import CsvCancelled, iter_csv_records
from core.dataset_live import LiveSession, recover
from core.dataset_store import archive, catalog, extract, metadata, run_dir, verify

SAMPLE = Path(__file__).parent / "fixtures/synthetic_raw.csv"


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "测试库"
        self.meta = metadata("桥面", light="前灯 A", split="test")

    def test_compressed_roundtrip_quality_duplicate_and_tamper(self) -> None:
        run = archive(self.root, SAMPLE, self.meta)
        self.assertEqual(catalog(self.root), [run])
        key = run["id"]
        self.assertEqual(verify(self.root, key), run)
        self.assertEqual(run["segments"], [[1, 1, 3], [1, 5, 5], [2, 1, 1]])
        self.assertEqual((run["gaps"], run["overwritten"], run["frames"]), (1, 2, 5))
        with self.assertRaises(ValueError):
            archive(self.root, SAMPLE, metadata("重复", split="dev"))
        output = self.root / "导出.csv"
        extract(self.root, key, output)
        self.assertEqual(output.read_bytes(), SAMPLE.read_bytes())
        with self.assertRaises(ValueError):
            extract(self.root, key, output)
        with self.assertRaises(ValueError):
            run_dir(self.root, "../../fake")
        (run_dir(self.root, key) / "raw.csv.gz").write_bytes(b"bad")
        with self.assertRaises(OSError):
            verify(self.root, key)

    def test_catalog_shows_healthy_runs_but_cli_rejects_partial_corpus(self) -> None:
        run = archive(self.root, SAMPLE, self.meta)
        invalid = self.root / "runs" / ("f" * 16)
        invalid.mkdir()
        (invalid / "manifest.json").write_text("{", encoding="utf-8")
        warnings = []
        self.assertEqual(catalog(self.root, warnings=warnings), [run])
        self.assertEqual(len(warnings), 1)
        with self.assertRaises(ValueError):
            catalog(self.root)

    def test_invalid_and_cancel_never_visible(self) -> None:
        with self.assertRaises(CsvCancelled):
            archive(self.root, SAMPLE, self.meta, cancelled=lambda: True)
        src = self.root / "invalid.csv"
        for data in (b"legacy", SAMPLE.read_bytes().replace(b",raw,", b",filtered,"),
                     SAMPLE.read_bytes().replace(b"v2,1,5,", b"v2,1,2,")):
            src.write_bytes(data)
            with self.assertRaises(ValueError):
                archive(self.root, src, self.meta)
        self.assertEqual(list((self.root / "runs").iterdir()), [])

    def test_live_preserves_all_despite_preview_merging(self) -> None:
        buf = CaptureBuffer()
        session = LiveSession(self.root, buf, self.meta)
        for i in range(1, 1001):
            buf.push([i % 256] * 128, i, i * .05)
        session.detach()
        buf.push([0] * 128, 1001, 51)
        item = session.finish()
        self.assertFalse(session.folder.exists())
        self.assertEqual(item["frames"], 1000)
        self.assertEqual(item["origin"], "live")
        data = list(iter_csv_records(run_dir(self.root, item["id"]) / "raw.csv.gz", require_raw=True))
        self.assertEqual(data[-1].pixels[10], 1000 % 256)
        self.assertEqual(buf.poll(False)[1], 1000)

    def test_interruption_recovery_and_cancel(self) -> None:
        for interrupt in [True, False]:
            buf = CaptureBuffer()
            session = LiveSession(self.root, buf, self.meta)
            buf.push([int(interrupt)] * 128, 3, 5.0)
            with self.assertRaises(ValueError if interrupt else CsvCancelled):
                session.finish(interrupted=interrupt, cancelled=lambda: True)
            with session.source.open("ab") as tail:
                tail.write(b"v2,1,4,")
            item = recover(self.root, session.source)
            self.assertEqual((item["frames"], item["origin"], item["split"]), (1, "recovered", "dev"))
            self.assertTrue(session.source.read_bytes().endswith(b"v2,1,4,"))

    def test_empty_session(self) -> None:
        session = LiveSession(self.root, CaptureBuffer(), self.meta)
        with self.assertRaises(ValueError):
            session.finish()
        self.assertFalse(session.folder.exists())
