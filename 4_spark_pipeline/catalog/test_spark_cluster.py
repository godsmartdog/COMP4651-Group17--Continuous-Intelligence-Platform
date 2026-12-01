"""Cluster session settings and hour-file parsing stay aligned with local mode."""

import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import catalog.build_catalog as job
from catalog.hour_parse import parse_hour_spec
from catalog.spark_runtime import spark_runtime_config
from catalog.test_build_catalog import _event, _write_hour


UTC = timezone.utc


class SparkRuntimeConfig(unittest.TestCase):
    def test_local_master_binds_loopback(self):
        config = spark_runtime_config("local[*]", hadoop_bin="/opt/hadoop/bin")
        self.assertEqual(config["spark.driver.host"], "127.0.0.1")
        self.assertEqual(config["spark.driver.bindAddress"], "127.0.0.1")
        self.assertEqual(config["spark.ui.enabled"], "false")
        self.assertEqual(config["spark.sql.shuffle.partitions"], "4")
        self.assertNotIn("spark.driver.port", config)

    def test_standalone_master_advertises_reachable_driver(self):
        previous = os.environ.get("SPARK_DRIVER_HOST")
        os.environ["SPARK_DRIVER_HOST"] = "10.0.1.20"
        try:
            config = spark_runtime_config(
                "spark://10.0.1.10:7077",
                hadoop_bin="/opt/hadoop/bin",
            )
        finally:
            if previous is None:
                os.environ.pop("SPARK_DRIVER_HOST", None)
            else:
                os.environ["SPARK_DRIVER_HOST"] = previous
        self.assertEqual(config["spark.driver.host"], "10.0.1.20")
        self.assertEqual(config["spark.driver.bindAddress"], "0.0.0.0")
        self.assertEqual(config["spark.driver.port"], "7078")
        self.assertEqual(config["spark.blockManager.port"], "7079")
        self.assertEqual(config["spark.ui.enabled"], "true")
        self.assertNotEqual(config["spark.driver.host"], "127.0.0.1")

    def test_catalog_cli_accepts_master(self):
        args = job.build_parser().parse_args(
            ["--bronze-root", "/data/bronze", "--lake-root", "/data/lake", "--master", "spark://10.0.1.10:7077"]
        )
        self.assertEqual(args.master, "spark://10.0.1.10:7077")


class HourParse(unittest.TestCase):
    def test_distributed_parser_matches_driver_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            bronze = Path(tmp)
            _write_hour(
                bronze,
                datetime(2024, 1, 1, tzinfo=UTC),
                "2024-01-05T00:00:00Z",
                [
                    _event("shared", 10, "WatchEvent", "2024-01-03T00:00:00Z", "old/name"),
                    "",
                    "not-json",
                ],
            )
            hours = job._load_hours(bronze)
            events, rejected = job._read_events(bronze, hours)
            source = hours[0].path.resolve().relative_to(bronze.resolve()).as_posix()
            rows = parse_hour_spec(
                (str(hours[0].path.resolve()), source, hours[0].archive_hour, hours[0].ingested_at)
            )
            self.assertEqual(
                [row[1:] for row in rows if row[0] == "e"],
                [event.to_row() for event in events],
            )
            self.assertEqual(
                [row[1:] for row in rows if row[0] == "q"],
                [item.to_row() for item in rejected],
            )
            self.assertFalse(any(row[0] == "err" for row in rows))


if __name__ == "__main__":
    unittest.main()
