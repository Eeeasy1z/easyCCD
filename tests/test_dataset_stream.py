from __future__ import annotations

import csv
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from core.csv_io import V2_HEADER, iter_csv_records
from core.dataset_stream import LiveSpool


class LiveSpoolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "实时.csv"

    def test_raw_format_snapshot_and_close(self) -> None:
        spool = LiveSpool(self.path, "=中文\n场景")
        pixels = list(range(128))
        spool.push(pixels, 1, 1.23456789)
        pixels[0] = 255
        spool.push(list(reversed(range(128))), 2, 2.0)
        spool.close()
        spool.close()
        self.assertEqual((spool.written, spool.dropped, spool.error), (2, 0, ""))
        self.assertTrue(self.path.read_bytes().startswith(b"\xef\xbb\xbf"))
        with self.path.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.reader(stream))
        self.assertEqual(rows[0], [*V2_HEADER, "数据来源", "批次覆盖帧数", "场景标签"])
        self.assertEqual(rows[1][:4], ["v2", "1", "1", "1.234568"])
        records = list(iter_csv_records(self.path, require_raw=True))
        self.assertEqual(records[0].pixels, tuple(range(128)))
        self.assertEqual((records[0].scene, records[0].overwritten), ("'=中文\n场景", 0))
        self.assertEqual(records[1].pixels, tuple(reversed(range(128))))

    def test_existing_file_and_invalid_capacity(self) -> None:
        self.path.write_text("existing", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            LiveSpool(self.path, "")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "existing")
        with self.assertRaises(ValueError):
            LiveSpool(self.path.with_name("other"), "", capacity=0)

    def test_overflow_preserves_prefix_and_rejects_later_frames(self) -> None:
        entered, release = threading.Event(), threading.Event()
        real_writer = csv.writer

        def blocked_writer(stream):
            writer = real_writer(stream)

            class Writer:
                def writerow(self, row):
                    if row[0] == "schema_version":
                        entered.set()
                        if not release.wait(5):
                            raise OSError("test timed out")
                    return writer.writerow(row)
            return Writer()

        with patch("core.dataset_stream.csv.writer", side_effect=blocked_writer):
            spool = LiveSpool(self.path, "场景", capacity=1)
            self.addCleanup(release.set)
            self.assertTrue(entered.wait(5))
            spool.push(list(range(128)), 1, 1.0)
            spool.push(list(range(128)), 2, 2.0)
            spool.push(list(range(128)), 3, 3.0)
            self.assertEqual(spool.dropped, 2)
            self.assertIn("full", spool.error)
            release.set()
            with self.assertRaises(ValueError):
                spool.close()
        self.assertEqual([r.frame_number for r in iter_csv_records(self.path, require_raw=True)], [1])
        self.assertEqual(spool.written, 1)

    def test_bad_frame_reports_failure_and_drains_prefix(self) -> None:
        spool = LiveSpool(self.path, "中文")
        spool.push(list(range(128)), 1, 1.0)
        spool.push([1], 2, 2.0)
        spool.push(list(range(128)), 3, 3.0)
        with self.assertRaises(ValueError):
            spool.close()
        self.assertEqual((spool.written, spool.dropped), (1, 2))
        self.assertEqual(len(list(iter_csv_records(self.path, require_raw=True))), 1)

    def test_concurrent_producers(self) -> None:
        spool = LiveSpool(self.path, "并发", capacity=1000)
        def produce(start):
            for frame in range(start, start + 50):
                spool.push(list(range(128)), frame, float(frame))

        threads = [threading.Thread(target=produce, args=(1 + 50 * i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        spool.close()
        records = list(iter_csv_records(self.path, require_raw=True))
        self.assertEqual({r.frame_number for r in records}, set(range(1, 201)))
        self.assertEqual((spool.written, spool.dropped, spool.error), (200, 0, ""))

    def test_fsync_failure_reported_to_all_closers(self) -> None:
        with patch("core.dataset_stream.os.fsync", side_effect=OSError("disk failure")):
            spool = LiveSpool(self.path, "")
            spool.push(list(range(128)), 1, 1.0)
            failures = []

            def close():
                try:
                    spool.close()
                except OSError as exc:
                    failures.append(str(exc))

            threads = [threading.Thread(target=close) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
                self.assertFalse(thread.is_alive())
            self.assertEqual(len(failures), 4)
            self.assertIn("disk failure", spool.error)
            self.assertTrue(self.path.exists())
            self.assertEqual(len(list(iter_csv_records(self.path, require_raw=True))), 1)

    def test_writer_failure_rejects_frames(self) -> None:
        with patch("core.dataset_stream.csv.writer", side_effect=OSError("write failure")):
            spool = LiveSpool(self.path, "")
            with self.assertRaisesRegex(OSError, "write failure"):
                spool.close()
            spool.push(list(range(128)), 1, 1.0)
            self.assertEqual(spool.dropped, 1)
            self.assertTrue(self.path.exists())


if __name__ == "__main__":
    unittest.main()
