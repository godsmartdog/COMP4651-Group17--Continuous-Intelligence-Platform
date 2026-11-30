"""Incremental hours must match a full rebuild, including delayed hours."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import catalog.build_catalog as job
import catalog.incremental as incremental
from catalog.test_build_catalog import _event, _write_hour


UTC = timezone.utc


def _gold_rows(spark, lake: Path):
    snapshot = (lake / "gold" / "catalog" / "CURRENT").read_text(encoding="utf-8").strip()
    frame = spark.read.parquet(str(lake / "gold" / "catalog" / f"snapshot_id={snapshot}" / "repositories"))
    rows = []
    for row in frame.sort("repo_id").collect():
        item = row.asDict(recursive=True)
        item.pop("snapshot_id")
        rows.append(item)
    return rows


class IncrementalCatalog(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self._tmp.name)
        self.bronze = self.root / "bronze"
        self.full_lake = self.root / "full"
        self.incr_lake = self.root / "incr"

    def tearDown(self):
        job._stop_spark()
        self._tmp.cleanup()

    def test_delayed_hour_matches_full_rebuild_and_rerun_is_stable(self):
        later = datetime(2024, 1, 3, tzinfo=UTC)
        earlier = datetime(2024, 1, 1, tzinfo=UTC)
        shared = _event("shared", 10, "WatchEvent", "2024-01-01T00:00:00Z", "old/name")
        _write_hour(
            self.bronze,
            later,
            "2024-01-03T02:00:00Z",
            [
                shared,
                _event("late", 11, "PushEvent", "2024-01-03T00:00:00Z", "octocat/new"),
            ],
        )
        first = incremental.process_incremental(self.bronze, self.incr_lake)
        _write_hour(
            self.bronze,
            earlier,
            "2024-01-02T00:00:00Z",
            [
                shared,
                _event("early", 10, "ForkEvent", "2024-01-01T00:00:00Z", "old/name"),
                "not-json",
            ],
        )
        second = incremental.process_incremental(self.bronze, self.incr_lake)
        self.assertNotEqual(first, second)

        job.build_catalog(self.bronze, self.full_lake)
        spark = job.spark_session()
        self.assertEqual(_gold_rows(spark, self.incr_lake), _gold_rows(spark, self.full_lake))
        incremental_rows = _gold_rows(spark, self.incr_lake)
        by_repo = {row["repo_id"]: row for row in incremental_rows}
        self.assertEqual(by_repo[10]["watch_count"], 1)
        self.assertEqual(by_repo[10]["fork_count"], 1)
        self.assertEqual(by_repo[10]["event_count"], 2)
        self.assertEqual(by_repo[11]["push_count"], 1)
        self.assertEqual(by_repo[10]["window_24h_fork_count"], 0)
        self.assertEqual(by_repo[10]["window_7d_fork_count"], 1)
        quarantine = spark.read.parquet(
            str(self.incr_lake / "silver" / "quarantine" / f"snapshot_id={second}")
        ).collect()
        self.assertEqual(len(quarantine), 1)
        self.assertEqual(quarantine[0]["reason"], "malformed_json")

        current = self.incr_lake / "gold" / "catalog" / "CURRENT"
        before = current.read_bytes()
        hour_dir = self.incr_lake / "silver" / "hour_events"
        signature = _signature(hour_dir)
        again = incremental.process_incremental(self.bronze, self.incr_lake)
        self.assertEqual(again, second)
        self.assertEqual(current.read_bytes(), before)
        self.assertEqual(_signature(hour_dir), signature)

    def test_same_anchor_updates_only_the_new_repository(self):
        _write_hour(
            self.bronze,
            datetime(2024, 2, 1, tzinfo=UTC),
            "2024-02-01T01:00:00Z",
            [_event("one", 1, "WatchEvent", "2024-02-01T00:00:00Z", "a/one")],
        )
        incremental.process_incremental(self.bronze, self.incr_lake)
        _write_hour(
            self.bronze,
            datetime(2024, 2, 1, 1, tzinfo=UTC),
            "2024-02-01T02:00:00Z",
            [_event("two", 2, "IssuesEvent", "2024-02-01T00:00:00Z", "b/two")],
        )
        incremental.process_incremental(self.bronze, self.incr_lake)
        job.build_catalog(self.bronze, self.full_lake)
        spark = job.spark_session()
        self.assertEqual(_gold_rows(spark, self.incr_lake), _gold_rows(spark, self.full_lake))
        quality = json.loads(
            (
                self.incr_lake
                / "gold"
                / "catalog"
                / f"snapshot_id={(self.incr_lake / 'gold' / 'catalog' / 'CURRENT').read_text(encoding='utf-8').strip()}"
                / "quality.json"
            ).read_text(encoding="utf-8")
        )
        self.assertTrue(all(quality["checks"].values()))


def _signature(directory: Path):
    files = []
    for path in sorted(item for item in directory.rglob("*") if item.is_file()):
        stat = path.stat()
        files.append((path.relative_to(directory).as_posix(), stat.st_mtime_ns, stat.st_size))
    return tuple(files)


if __name__ == "__main__":
    unittest.main()
