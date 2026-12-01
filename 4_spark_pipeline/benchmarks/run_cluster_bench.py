"""Time a full catalog rebuild against an incremental update on a Spark master.

Synthetic hours are the default. Pass --bronze-root to time real GH Archive
hours instead. Spark startup is warmed once and is not included in the medians.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import catalog.build_catalog as job
import catalog.incremental as incremental
from catalog.test_build_catalog import _event, _write_hour


UTC = timezone.utc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare full and incremental catalog runs.")
    parser.add_argument("--bronze-root", default=os.environ.get("GITPULSE_BRONZE_ROOT", ""))
    parser.add_argument("--work-root", default=os.environ.get("GITPULSE_BENCH_WORK_ROOT", ""))
    parser.add_argument("--master", default=os.environ.get("SPARK_MASTER", "local[*]"))
    parser.add_argument("--hours", type=int, default=int(os.environ.get("GITPULSE_BENCH_HOURS", "4")))
    parser.add_argument("--events", type=int, default=int(os.environ.get("GITPULSE_BENCH_EVENTS", "10000")))
    parser.add_argument("--repeats", type=int, default=int(os.environ.get("GITPULSE_BENCH_REPEATS", "3")))
    args = parser.parse_args(argv)
    if args.repeats < 1:
        print("error: repeats must be at least 1", file=sys.stderr)
        return 1

    owned_root = not args.work_root
    root = Path(args.work_root) if args.work_root else Path(tempfile.mkdtemp(prefix="gitpulse-cluster-bench-"))
    root.mkdir(parents=True, exist_ok=True)
    synthetic = not args.bronze_root
    bronze = root / "bronze" if synthetic else Path(args.bronze_root)
    try:
        if synthetic:
            _synthetic_bronze(bronze, args.hours, args.events)
        elif not bronze.is_dir():
            print(f"error: bronze root does not exist: {bronze}", file=sys.stderr)
            return 1

        job._stop_spark()
        session = job.spark_session(args.master)
        base = root / "base"
        if base.exists():
            shutil.rmtree(base)
        _process_without_last_hour(bronze, base, args.master, session)
        warmup_full, warmup_incremental, _, _ = _time_pair(root, bronze, base, args.master, session, "warmup")
        expected = _event_total(warmup_full)
        equal = _event_total(warmup_incremental) == expected
        full_times = []
        incremental_times = []
        for index in range(args.repeats):
            full_lake, trial, full_elapsed, incremental_elapsed = _time_pair(
                root, bronze, base, args.master, session, str(index)
            )
            full_times.append(full_elapsed)
            incremental_times.append(incremental_elapsed)
            equal = equal and _event_total(full_lake) == _event_total(trial) == expected
        report = _report(args, session, bronze, expected, equal, full_times, incremental_times)
        path = _write_output(report)
        summary = {
            "ok": report["ok"],
            "master": report["master"],
            "median_full_seconds": report["median_full_seconds"],
            "median_incremental_seconds": report["median_incremental_seconds"],
            "events": report["events"],
        }
        print(json.dumps(summary, indent=2))
        print(path)
        return 0 if equal else 1
    finally:
        job._stop_spark()
        if owned_root:
            shutil.rmtree(root, ignore_errors=True)


def _synthetic_bronze(bronze: Path, hours: int, per_hour: int) -> None:
    start = datetime(2024, 5, 1, tzinfo=UTC)
    for hour_index in range(hours):
        hour = start + timedelta(hours=hour_index)
        stamp = hour.strftime("%Y-%m-%dT%H:%M:%SZ")
        lines = []
        for event_index in range(per_hour):
            repo_id = event_index % 1000 + 1
            kind = "WatchEvent" if event_index % 2 == 0 else "PushEvent"
            lines.append(
                _event(
                    f"h{hour_index}-e{event_index}",
                    repo_id,
                    kind,
                    stamp,
                    f"bench/repo-{repo_id}",
                )
            )
        _write_hour(bronze, hour, "2024-05-02T00:00:00Z", lines)


def _process_without_last_hour(bronze: Path, lake: Path, master: str, session) -> None:
    last, held = _move_last_hour(bronze)
    try:
        incremental.process_incremental(bronze, lake, master=master, spark=session)
    finally:
        shutil.move(str(held), str(last))


def _time_pair(root: Path, bronze: Path, base: Path, master: str, session, name: str):
    full_lake = root / f"full-{name}"
    trial = root / f"incr-{name}"
    if full_lake.exists():
        shutil.rmtree(full_lake)
    if trial.exists():
        shutil.rmtree(trial)
    started = time.perf_counter()
    job.build_catalog(bronze, full_lake, master=master, spark=session)
    full_elapsed = time.perf_counter() - started
    shutil.copytree(base, trial)
    started = time.perf_counter()
    incremental.process_incremental(bronze, trial, master=master, spark=session)
    incremental_elapsed = time.perf_counter() - started
    return full_lake, trial, full_elapsed, incremental_elapsed


def _move_last_hour(bronze: Path) -> tuple[Path, Path]:
    hours = sorted(
        path
        for path in (bronze / "gharchive").glob("year=*/month=*/day=*/hour=*")
        if path.is_dir()
    )
    if len(hours) < 2:
        raise SystemExit("bronze needs at least two hours to compare incremental work")
    last = hours[-1]
    held_dir = bronze / "_held_hour"
    held_dir.mkdir(exist_ok=True)
    held = held_dir / f"{last.parent.parent.parent.name}-{last.parent.parent.name}-{last.parent.name}-{last.name}"
    shutil.move(str(last), str(held))
    return last, held


def _event_total(lake: Path) -> int:
    import pyarrow.parquet as pq

    snapshot = (lake / "gold" / "catalog" / "CURRENT").read_text(encoding="utf-8").strip()
    table = pq.read_table(
        lake / "gold" / "catalog" / f"snapshot_id={snapshot}" / "repositories",
        columns=["event_count"],
    )
    return sum(table.column("event_count").to_pylist())


def _report(args, session, bronze: Path, events: int, equal: bool, full_times: list[float], incremental_times: list[float]) -> dict:
    context = session.sparkContext
    return {
        "ok": equal,
        "master": args.master,
        "bronze_root": str(bronze),
        "events": events,
        "repeats": args.repeats,
        "full_seconds": [round(value, 4) for value in full_times],
        "incremental_seconds": [round(value, 4) for value in incremental_times],
        "median_full_seconds": round(statistics.median(full_times), 4),
        "median_incremental_seconds": round(statistics.median(incremental_times), 4),
        "min_full_seconds": round(min(full_times), 4),
        "max_full_seconds": round(max(full_times), 4),
        "min_incremental_seconds": round(min(incremental_times), 4),
        "max_incremental_seconds": round(max(incremental_times), 4),
        "default_parallelism": context.defaultParallelism,
        "spark_version": session.version,
        "application_id": context.applicationId,
        "ui": context.uiWebUrl,
        "cpu_count": os.cpu_count(),
    }


def _write_output(report: dict) -> Path:
    path = Path(__file__).resolve().parent / "cluster_results.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    raise SystemExit(main())
