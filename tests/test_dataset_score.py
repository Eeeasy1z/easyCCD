from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from core.csv_io import CsvCancelled
from core.dataset_score import score_report, validate_labels
from core.firmware_replay import FIELDS, MODES, analyze

SAMPLE = Path(__file__).parent / "fixtures/synthetic_raw.csv"


class DatasetScoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.report = Path(self.folder.name) / "report.csv"
        self.failures = Path(self.folder.name) / "failures.csv"
        self.failures.write_bytes(b"previous")

    def write_report(self, rows: list[tuple[int, int, tuple[int, int, int]]]) -> None:
        header = ["源行", "批次", "帧号", *(f"{mode}_{field}" for mode in MODES for field in FIELDS)]
        with self.report.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(header)
            for line, (batch, frame, counts) in enumerate(rows, 2):
                writer.writerow([line, batch, frame, *[value for count in counts for value in (count, "", "", "", "=unsafe")]])

    def test_scoring_and_safe_output(self) -> None:
        self.write_report([(1, 10, (0, 1, 2)), (1, 11, (2, 0, 1)),
                           (1, 12, (1, 2, 0)), (1, 13, (5, 5, 4)), (2, 1, (0, 0, 0))])
        labels = [dict(batch=1, start=10, end=10, peaks=1, note="=bad"),
                  dict(batch=1, start=11, end=11, peaks=0, note="+bad"),
                  dict(batch=1, start=12, end=12, peaks=2, note="@bad"),
                  dict(batch=1, start=13, end=13, peaks=5, note="safe")]
        scores = score_report(self.report, labels, self.failures)
        self.assertEqual(scores["default"], dict(total=5, labeled=4, correct=1, miss=1,
                                                 false_positive=1, wrong_count=1, zero=2))
        self.assertEqual(scores["low"], dict(total=5, labeled=4, correct=4, miss=0,
                                             false_positive=0, wrong_count=0, zero=2))
        self.assertEqual(scores["high"], dict(total=5, labeled=4, correct=0, miss=1,
                                              false_positive=1, wrong_count=2, zero=2))
        self.assertTrue(self.failures.read_bytes().startswith(b"\xef\xbb\xbf"))
        with self.failures.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[0]["备注"], "'=bad")
        self.assertEqual(rows[0]["实际峰区间"], "'=unsafe")
        self.assertEqual((rows[0]["源行"], rows[0]["批次"], rows[0]["帧号"], rows[0]["档位"]),
                         ("2", "1", "10", "default"))

    def test_empty_labels_and_generated_report(self) -> None:
        def run(engine, mode, frames, result, cancelled):
            result.writelines(f"{i},0,,,,\n" for i in range(1, 6))
            result.seek(0)
            return "1234567", False, False

        with patch("core.firmware_replay._run", side_effect=run):
            analyze(SAMPLE, self.report, Path(sys.executable))
        stats = score_report(self.report, [], self.failures)
        self.assertTrue(all(s["total"] == s["zero"] == 5 and s["labeled"] == 0 for s in stats.values()))
        with self.failures.open(encoding="utf-8-sig", newline="") as stream:
            self.assertEqual(len(list(csv.reader(stream))), 1)

    def test_invalid_labels(self) -> None:
        base = dict(batch=1, start=1, end=3, peaks=0, note="")
        for change in (dict(batch=0), dict(start=0), dict(end=0), dict(peaks=6),
                       dict(peaks=True), dict(note=None), dict(start=1.5)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_labels([{**base, **change}])
        with self.assertRaises(ValueError):
            validate_labels([base, {**base, "start": 3, "end": 4}])
        validate_labels([base, {**base, "start": 4, "end": 5}, {**base, "batch": 2}])

    def test_batch_order_and_labeled_interval(self) -> None:
        labels = [dict(batch=8, start=3, end=4, peaks=1, note="")]
        self.write_report([(8, 2, (0, 0, 0)), (8, 3, (1, 1, 1)),
                           (8, 4, (1, 1, 1)), (2, 1, (0, 0, 0))])
        self.assertEqual(score_report(self.report, labels, self.failures)["default"]["correct"], 2)
        self.failures.write_bytes(b"previous")
        for frames in ([(8, 1), (2, 1), (8, 2)], [(8, 2), (8, 1)], [(8, 1), (8, 1)]):
            with self.subTest(frames=frames):
                self.write_report([(batch, frame, (0, 0, 0)) for batch, frame in frames])
                with self.assertRaises(ValueError):
                    score_report(self.report, [], self.failures)
                self.assertEqual(self.failures.read_bytes(), b"previous")

    def test_gaps_duplicates_and_cancel_preserve_output(self) -> None:
        labels = [dict(batch=1, start=1, end=3, peaks=0, note="")]
        for frames in ([1, 3], [1, 2], [2, 3], [1, 2, 2, 3]):
            with self.subTest(frames=frames):
                self.write_report([(1, f, (0, 0, 0)) for f in frames])
                with self.assertRaises(ValueError):
                    score_report(self.report, labels, self.failures)
                self.assertEqual(self.failures.read_bytes(), b"previous")
        self.write_report([(1, f, (0, 0, 0)) for f in (1, 2, 3)])
        calls = iter([False, False, False, False, True])
        with self.assertRaises(CsvCancelled):
            score_report(self.report, labels, self.failures, cancelled=lambda: next(calls))
        self.assertEqual(self.failures.read_bytes(), b"previous")
        with self.assertRaises(ValueError):
            score_report(self.report, labels, self.report)


if __name__ == "__main__":
    unittest.main()
