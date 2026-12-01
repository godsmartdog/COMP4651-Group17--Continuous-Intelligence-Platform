"""Apply new or delayed GH Archive hours without reparsing cached hours.

Gold still uses the full-catalog anchor. When that anchor moves, every
repository row is recomputed. When it does not, only repositories touched by
the changed hours are recomputed, and the other rows are carried forward.
Both paths call the same gold function as a full rebuild.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from pyspark.sql import DataFrame, SparkSession

from catalog.build_catalog import (
    _choose_metadata,
    _current_id,
    _event_schema,
    _fingerprint_lines,
    _load_hours,
    _load_responses,
    _passing_checks,
    _reject_schema,
    _release_frame,
    _remove_tree,
    _replace,
    _snapshot_id,
    prepare_spark_env,
    publish_current,
    publish_frames,
    read_hour_frames,
    spark_session,
    _stop_spark,
)
import schemas


def process_incremental(
    bronze_root: Path | str,
    lake_root: Path | str,
    master: str = "local[*]",
    spark: SparkSession | None = None,
) -> str:
    """Parse hours whose archive hash changed and publish the catalog."""
    bronze = Path(bronze_root)
    lake = Path(lake_root)
    hours = _load_hours(bronze)
    responses = _load_responses(bronze)
    snapshot_id = _snapshot_id(_fingerprint_lines(hours, responses))
    ledger = _read_ledger(lake)
    known = {hour.archive_hour for hour in hours}
    changed = [
        hour
        for hour in hours
        if ledger["hours"].get(hour.archive_hour) != hour.sha256
        or not _hour_dir(lake, hour.archive_hour, "hour_events").is_dir()
    ]
    removed = [hour for hour in ledger["hours"] if hour not in known]
    enrichment = _enrichment_token(responses)
    metadata_changed = ledger.get("enrichment_sha256") != enrichment

    owned = spark is None
    needs_spark = bool(changed or removed) or _passing_checks(lake, snapshot_id) is None
    if needs_spark and spark is None:
        spark = spark_session(master)
    try:
        affected: set[int] = set()
        if spark is not None:
            for hour in changed:
                affected |= _partition_repo_ids(spark, _hour_dir(lake, hour.archive_hour, "hour_events"))
                events, rejected = read_hour_frames(spark, bronze, [hour])
                try:
                    affected |= {
                        int(row["repo_id"])
                        for row in events.select("repo_id").distinct().collect()
                    }
                    _store_hour(spark, lake, hour.archive_hour, events, rejected)
                finally:
                    _release_frame(events)
                    _release_frame(rejected)
            for archive_hour in removed:
                affected |= _partition_repo_ids(spark, _hour_dir(lake, archive_hour, "hour_events"))
                _remove_tree(_hour_dir(lake, archive_hour, "hour_events"))
                _remove_tree(_hour_dir(lake, archive_hour, "hour_quarantine"))

        passing = _passing_checks(lake, snapshot_id)
        if not changed and not removed and not metadata_changed and passing is not None:
            if _current_id(lake) != snapshot_id:
                publish_current(lake, snapshot_id, passing)
            _write_ledger(lake, hours, enrichment)
            return snapshot_id

        if spark is None:
            spark = spark_session(master)
        events = _load_partitions(spark, lake, "hour_events", _event_schema())
        quarantine = _load_partitions(spark, lake, "hour_quarantine", _reject_schema())
        publish_frames(
            spark,
            events,
            quarantine,
            _choose_metadata(responses),
            snapshot_id,
            lake,
            affected=affected,
            metadata_changed=metadata_changed,
        )
        _write_ledger(lake, hours, enrichment)
        return snapshot_id
    finally:
        if owned:
            _stop_spark()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Incrementally publish the catalog from bronze hours.")
    parser.add_argument("--bronze-root", required=True)
    parser.add_argument("--lake-root", required=True)
    parser.add_argument("--master", default=os.environ.get("SPARK_MASTER", "local[*]"))
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        prepare_spark_env()
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    try:
        print(process_incremental(args.bronze_root, args.lake_root, master=args.master))
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


def _hour_dir(lake: Path, archive_hour: str, kind: str) -> Path:
    return lake / "silver" / kind / ("hour=" + archive_hour.replace(":", "-"))


def _store_hour(
    spark: SparkSession,
    lake: Path,
    archive_hour: str,
    events: DataFrame,
    rejected: DataFrame,
) -> None:
    _replace_frame(spark, _hour_dir(lake, archive_hour, "hour_events"), events)
    _replace_frame(spark, _hour_dir(lake, archive_hour, "hour_quarantine"), rejected)


def _replace_frame(spark: SparkSession, destination: Path, frame: DataFrame) -> None:
    partial = destination.with_name(destination.name + ".partial")
    _remove_tree(partial)
    from catalog.build_catalog import _write_parquet

    _write_parquet(frame, partial)
    _remove_tree(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _replace(partial, destination)


def _load_partitions(spark: SparkSession, lake: Path, kind: str, schema) -> DataFrame:
    root = lake / "silver" / kind
    if not root.is_dir():
        return spark.createDataFrame([], schema)
    dirs = sorted(
        path
        for path in root.glob("hour=*")
        if path.is_dir() and not path.name.endswith(".partial")
    )
    if not dirs:
        return spark.createDataFrame([], schema)
    return spark.read.schema(schema).parquet(*[str(path) for path in dirs])


def _partition_repo_ids(spark: SparkSession, path: Path) -> set[int]:
    if not path.is_dir():
        return set()
    rows = spark.read.parquet(str(path)).select("repo_id").distinct().collect()
    return {int(row["repo_id"]) for row in rows}


def _ledger_path(lake: Path) -> Path:
    return lake / "silver" / "hours" / "ledger.json"


def _read_ledger(lake: Path) -> dict[str, object]:
    path = _ledger_path(lake)
    if not path.is_file():
        return {"hours": {}, "enrichment_sha256": ""}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"hours": {}, "enrichment_sha256": ""}
    hours = data.get("hours")
    if not isinstance(hours, dict):
        hours = {}
    token = data.get("enrichment_sha256")
    return {
        "hours": {str(key): str(value) for key, value in hours.items()},
        "enrichment_sha256": "" if not isinstance(token, str) else token,
    }


def _write_ledger(lake: Path, hours: list, enrichment: str) -> None:
    payload = {
        "hours": {hour.archive_hour: hour.sha256 for hour in hours},
        "enrichment_sha256": enrichment,
    }
    encoded = json.dumps(payload, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    schemas.atomic_write(_ledger_path(lake), encoded)


def _enrichment_token(responses: list[Path]) -> str:
    lines = _fingerprint_lines([], responses)
    payload = "".join(f"{line}\n" for line in sorted(lines)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
