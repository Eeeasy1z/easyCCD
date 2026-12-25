from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from core.csv_io import CsvCancelled
from core.dataset_lab import describe, evaluate, read_labels, read_result, save_labels, StaleLabels
from core.dataset_store import archive, metadata

SAMPLE = Path(__file__).parent / "fixtures/synthetic_raw.csv"
ENGINE = os.getenv("EASYCCD_REPLAY_ENGINE")


def example(frame: int, peaks: int) -> dict:
    return dict(batch=1, start=frame, end=frame, peaks=peaks, note="模拟")


class LabTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.item = archive(self.root, SAMPLE, metadata("仿真", split="demo"))
        self.key = self.item["id"]

    def test_mutation_conflict_and_gap(self) -> None:
        labels = [example(2, 1)]
        save_labels(self.root, self.key, labels, [])
        with self.assertRaises(StaleLabels):
            save_labels(self.root, self.key, [], [])
        with self.assertRaises(ValueError):
            save_labels(self.root, self.key, [dict(example(3, 2), end=5)], labels)
        self.assertEqual(read_labels(self.root, self.item), labels)
        self.assertEqual(save_labels(self.root, self.key, [], labels), [])

    def test_cancel_no_partial_report(self) -> None:
        with patch("core.dataset_lab.analyze", side_effect=CsvCancelled), self.assertRaises(CsvCancelled):
            evaluate(self.root, [self.key], Path(sys.executable))
        self.assertEqual(list((self.root / "reports").iterdir()), [])

    @unittest.skipUnless(ENGINE, "Set EASYCCD_REPLAY_ENGINE for integration")
    def test_two_samples_snapshots_and_baseline(self) -> None:
        engine = Path(ENGINE)
        other = self.root / "another.csv"
        other.write_bytes(SAMPLE.read_bytes().replace(b"v2,1,1,2.000000", b"v2,1,1,8.000000"))
        key2 = archive(self.root, other, metadata("第二次", split="demo"))["id"]
        labels = [example(1, 0), example(2, 1), example(3, 2)]
        save_labels(self.root, self.key, labels, [])
        baseline = evaluate(self.root, [self.key, key2], engine)
        second = evaluate(self.root, [key2, self.key], engine)
        self.assertIn("符合数变化 +0", describe(second, baseline))
        stats = read_result(baseline)["totals"]
        self.assertEqual((stats["default"]["total"], stats["low"]["labeled"]), (10, 3))
        self.assertEqual((stats["default"]["miss"], stats["low"]["correct"]), (1, 3))
        self.assertIn("miss", (baseline / f"{self.key}-errors.csv").read_text(encoding="utf-8-sig"))
        save_labels(self.root, self.key, [], labels)
        after = evaluate(self.root, [self.key, key2], engine)
        self.assertIn("无标注", describe(after))
        self.assertEqual(read_result(baseline)["totals"], stats)
        with self.assertRaises(ValueError):
            describe(after, baseline)
