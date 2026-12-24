from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from core.csv_io import CsvCancelled, CsvRowError, export_batches_atomic, iter_csv_records, load_playback


class CsvIOTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "data.csv"

    def write(self, rows):
        with self.path.open("w", encoding="utf-8-sig", newline="") as stream:
            csv.writer(stream).writerows(rows)

    def test_versions_metadata_file_order_and_playback_sort(self) -> None:
        header = ["schema_version", "批次", "帧号", "时间戳"] + [f"像素{i}" for i in range(128)]
        header += ["数据来源", "批次覆盖帧数", "场景标签"]
        self.write([header, ["v2", 2, 9, 2, *range(128), "raw", 7, "line1\nline2"],
                    ["v2", 1, 8, 1, *range(128), "raw", 0, "scene"]])
        records = list(iter_csv_records(self.path))
        self.assertEqual([r.frame_number for r in records], [9, 8])
        self.assertEqual((records[0].line_number, records[1].line_number), (3, 4))
        self.assertEqual((records[0].version, records[0].batch, records[0].raw_source,
                          records[0].overwritten, records[0].scene), ("v2", 2, "raw", 7, "line1\nline2"))
        self.assertEqual(records[0].pixels, tuple(range(128)))
        self.assertEqual([f[0] for f in load_playback(self.path)[0]], [8, 9])

    def test_strict_raw_input_rejects_unknown_source_and_moved_columns(self) -> None:
        header = ["schema_version", "批次", "帧号", "时间戳"] + [f"像素{i}" for i in range(128)] + ["数据来源"]
        row = ["v2", 1, 1, 1.0, *range(128), "filtered"]
        self.write([header, row])
        with self.assertRaises(CsvRowError):
            list(iter_csv_records(self.path, require_raw=True))
        row[-1] = "raw"
        header[7], header[8] = header[8], header[7]
        self.write([header, row])
        with self.assertRaises(CsvRowError):
            list(iter_csv_records(self.path, require_raw=True))

    def test_legacy_and_v1(self):
        for header, row, version in [(["帧号", "时间戳"], [3, 2.5, *range(128)], "legacy"),
                                     (["schema_version", "帧号", "时间戳"], ["v1", 3, 2.5, *range(128)], "v1")]:
            self.write([header, row])
            record = next(iter_csv_records(self.path))
            self.assertEqual((record.version, record.batch, record.raw_source, record.scene), (version, None, None, None))

    def test_invalid_rows_report_line_or_skip(self) -> None:
        self.write([["帧号", "时间戳"], [1, "nan", *range(128)], [2, 1, *range(128)]])
        with self.assertRaises(CsvRowError) as caught:
            list(iter_csv_records(self.path))
        self.assertEqual(caught.exception.line_number, 2)
        self.assertEqual([r.frame_number for r in iter_csv_records(self.path, skip_invalid=True)], [2])

    def test_atomic_failure_and_cancel_preserve_target_and_clean_temp(self) -> None:
        self.path.write_text("old", encoding="utf-8")
        batch = SimpleNamespace(scene="=test", overwritten=2, frames=[(1, 1.0, list(range(128)))])
        for kwargs in ({"cancelled": lambda: True}, {}):
            with self.subTest(kwargs=kwargs):
                with patch("pathlib.Path.replace", side_effect=OSError("failed")) if not kwargs else nullcontext():
                    with self.assertRaises(CsvCancelled if kwargs else OSError):
                        export_batches_atomic(self.path, [(1, batch)], **kwargs)
                self.assertEqual(self.path.read_text(), "old")
                self.assertEqual(list(Path(self.tmp.name).iterdir()), [self.path])
        export_batches_atomic(self.path, [(1, batch)])
        record = next(iter_csv_records(self.path))
        self.assertEqual((record.raw_source, record.overwritten, record.scene), ("raw", 2, "'=test"))
