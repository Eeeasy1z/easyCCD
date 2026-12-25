from __future__ import annotations

import csv
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from core.csv_io import CsvCancelled, CsvRowError
from core.firmware_replay import _prepare, _read_result, _run, analyze

SAMPLE = Path(__file__).parent / "fixtures/synthetic_raw.csv"
ENGINE = os.getenv("EASYCCD_REPLAY_ENGINE")


class ReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.source = Path(folder.name) / "原始信号.csv"
        self.source.write_bytes(SAMPLE.read_bytes())
        self.target = self.source.with_name("离线结果.csv")
        self.target.write_bytes(b"keep")

    def test_batch_gap_and_clock_reversal(self) -> None:
        frames = io.BytesIO()
        meta = io.StringIO()
        self.assertEqual(_prepare(self.source, frames, meta, lambda: False), (5, 3))
        records = frames.getvalue().splitlines()
        self.assertEqual([row[:1] for row in records], [b"R", b"C", b"C", b"R", b"R"])
        self.assertTrue(all(len(row) == 257 for row in records))
        self.assertEqual(records[1][101:121], b"06" * 10)
        self.assertEqual([row[-1] for row in csv.reader(meta)], ["batch", "", "", "gap", "batch"])

    def test_input_validation_before_launch(self) -> None:
        raw = SAMPLE.read_text(encoding="utf-8-sig")
        for bad in ("帧号,时间戳\n", raw.replace(",raw,", ",filtered,"),
                    raw.replace("v2,1,2,", "v2,1,1,"), raw.replace("v2,1,5,", "v2,1,2,")):
            self.source.write_text(bad, encoding="utf-8")
            with patch("subprocess.Popen") as launch, self.assertRaises(CsvRowError):
                analyze(self.source, self.target, Path(sys.executable))
            launch.assert_not_called()
        with self.assertRaises(ValueError):
            analyze(self.source, self.source, Path(sys.executable))
        self.assertEqual(self.target.read_bytes(), b"keep")

    def test_reject_malformed_results(self) -> None:
        for text in ("2,0,,,,", "1,2,0.0,4,1,1:7;5:8", "1,1,0.0,,1,1:128", "1,0,0.0,,,", "1,2,1.0,,1,1:3;4:6"):
            with self.assertRaises(ValueError):
                _read_result(io.StringIO(text), 1)
        with patch("subprocess.Popen") as popen:
            worker = popen.return_value.__enter__.return_value
            worker.poll.return_value = worker.returncode = 0
            with self.assertRaisesRegex(ValueError, "版本"):
                _run(Path("unused"), "low", io.BytesIO(), io.StringIO("CCD-REPLAY-1,abcdef0,high,0,0\n"), lambda: False)

    def test_report_failure_does_not_replace_previous_report(self) -> None:
        for issue in ("revision", "short", "extra", "cancel"):
            def run(engine, mode, frames, result, cancelled):
                n = {"short": 4, "extra": 6}.get(issue, 5)
                result.writelines(f"{i + 1},0,,,,\n" for i in range(n))
                result.seek(0)
                return (mode if issue == "revision" else "1234567", False, False)

            with patch("core.firmware_replay._run", side_effect=run) as worker:
                with self.assertRaises(CsvCancelled if issue == "cancel" else ValueError):
                    analyze(self.source, self.target, Path(sys.executable),
                            cancelled=lambda: issue == "cancel" and worker.call_count == 3)
            self.assertEqual(self.target.read_bytes(), b"keep")
            self.assertEqual(set(self.source.parent.iterdir()), {self.source, self.target})

    @unittest.skipUnless(ENGINE, "Set EASYCCD_REPLAY_ENGINE to the robot host build")
    def test_real_robot_detector_and_cli(self) -> None:
        summary = analyze(self.source, self.target, Path(ENGINE))
        self.assertEqual((summary.frames, summary.segments, summary.changed), (5, 3, 1))
        self.assertFalse(summary.normalized or summary.width_filter)
        self.assertEqual([s.longest_zero for s in summary.stats.values()], [2, 1, 2])
        with self.target.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual([r["历史重置"] for r in rows], ["batch", "", "", "gap", "batch"])
        self.assertEqual(rows[1]["low_峰区间"], "52:63")
        self.assertEqual(rows[1]["default_峰数"], "0")
        self.assertEqual(rows[2]["default_峰区间"], "32:40;80:88")
        self.assertEqual(rows[2]["default_双峰内距px"], "40")
        self.assertEqual(rows[2]["default_中心误差px"], "-7.5")
        before = self.target.read_bytes()
        cmd = [sys.executable, "-X", "utf8", str(SAMPLE.parents[2] / "src/replay.py"), str(self.source),
               "--engine", ENGINE, "--output", str(self.target)]
        self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
        self.assertEqual(self.target.read_bytes(), before)
        subprocess.run([*cmd, "--replace"], capture_output=True, check=True)
        self.assertEqual(self.target.read_bytes(), before)
