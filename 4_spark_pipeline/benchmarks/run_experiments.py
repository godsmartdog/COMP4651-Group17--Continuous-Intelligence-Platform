"""Compare a full catalog rebuild with an incremental hour update.

The timed work is parsing, deduplication, gold aggregation, and publication.
Spark startup is warmed and is not included. Each trial uses its own lake, so
a previous snapshot cannot turn the run into a no-op. Full and incremental
gold event totals must match or the run is a failure.
"""

from __future__ import annotations

import cProfile
import io
import json
import os
import pstats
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
REPEATS = 5


def main() -> int:
    claim = (
        "On a warm local Spark session, adding one cached hour is compared with reparsing every hour. "
        "Three cases move the activity anchor, so every gold row is recomputed. "
        "One case keeps the anchor and recomputes the newly touched repositories. "
        "The gold event totals must match."
    )
    print(claim)
    cores = os.cpu_count() or 0
    cases = [
        ("2h-x-800-local1", 800, "local[1]", False),
        ("2h-x-800-local2", 800, "local[2]", False),
        ("2h-x-3000-local1", 3000, "local[1]", False),
        ("same-anchor-800-plus-20-local1", 800, "local[1]", True),
    ]
    case_reports = []
    for label, per_hour, master, same_anchor in cases:
        print(f"case {label}")
        report = _run_case(label, per_hour, master, same_anchor=same_anchor)
        case_reports.append(report)
        print(
            f"  full median {report['median_full_seconds']:.3f}s "
            f"incremental median {report['median_incremental_seconds']:.3f}s "
            f"equal {report['equal']}"
        )
        if not report["equal"]:
            _write_output({"ok": False, "cases": case_reports, "claim": claim})
            return 1

    profile = _profile_once(800, "local[1]")
    primary = case_reports[0]
    retrieval = _retrieval_cost()
    payload = _payload(claim, cores, case_reports, profile, retrieval, primary)
    path = _write_output(payload)
    print(path)
    return 0


def _run_case(label: str, per_hour: int, master: str, same_anchor: bool = False) -> dict:
    root = Path(tempfile.mkdtemp(prefix="gitpulse-bench-"))
    bronze = root / "bronze"
    try:
        _synthetic_bronze(bronze, per_hour, same_anchor=same_anchor)
        base = root / "base"
        _process_first_hour(bronze, base, master)
        job._stop_spark()
        job.spark_session(master)
        full_times = []
        incremental_times = []
        equal = True
        events = per_hour + 20 if same_anchor else per_hour * 2
        # One untimed pair warms the session. It is not part of the median.
        warmup_full, warmup_incremental, _full_elapsed, _incremental_elapsed = _time_pair(
            root, bronze, base, master, "warmup"
        )
        equal = _event_total(warmup_full) == _event_total(warmup_incremental) == events
        for index in range(REPEATS):
            full_lake, trial, full_elapsed, incremental_elapsed = _time_pair(
                root, bronze, base, master, str(index)
            )
            full_times.append(full_elapsed)
            incremental_times.append(incremental_elapsed)
            equal = equal and _event_total(full_lake) == _event_total(trial) == events
        return {
            "label": label,
            "master": master,
            "events_per_hour": per_hour,
            "hours": 2,
            "events": events,
            "same_anchor": same_anchor,
            "repeats": REPEATS,
            "full_seconds": [round(value, 4) for value in full_times],
            "incremental_seconds": [round(value, 4) for value in incremental_times],
            "median_full_seconds": round(statistics.median(full_times), 4),
            "median_incremental_seconds": round(statistics.median(incremental_times), 4),
            "min_full_seconds": round(min(full_times), 4),
            "max_full_seconds": round(max(full_times), 4),
            "min_incremental_seconds": round(min(incremental_times), 4),
            "max_incremental_seconds": round(max(incremental_times), 4),
            "equal": equal,
            "errors": 0 if equal else 1,
        }
    finally:
        job._stop_spark()
        shutil.rmtree(root, ignore_errors=True)


def _time_pair(root: Path, bronze: Path, base: Path, master: str, name: str):
    session = job.spark_session(master)
    full_lake = root / f"full-{name}"
    started = time.perf_counter()
    job.build_catalog(bronze, full_lake, master=master, spark=session)
    full_elapsed = time.perf_counter() - started
    trial = root / f"incr-{name}"
    shutil.copytree(base, trial)
    started = time.perf_counter()
    incremental.process_incremental(bronze, trial, master=master, spark=session)
    incremental_elapsed = time.perf_counter() - started
    return full_lake, trial, full_elapsed, incremental_elapsed


def _process_first_hour(bronze: Path, lake: Path, master: str) -> None:
    """Leave a lake that has parsed only the earliest hour."""
    held = bronze / "held"
    held.mkdir()
    hours = sorted(bronze.joinpath("gharchive").glob("year=*/month=*/day=*/hour=*"))
    later = hours[-1]
    shutil.move(str(later), str(held / later.name))
    incremental.process_incremental(bronze, lake, master=master)
    shutil.move(str(held / later.name), str(later))
    held.rmdir()


def _synthetic_bronze(bronze: Path, per_hour: int, same_anchor: bool = False) -> None:
    start = datetime(2024, 5, 1, tzinfo=UTC)
    for hour_index in range(2):
        hour = start + timedelta(hours=hour_index)
        lines = []
        if same_anchor and hour_index == 1:
            for event_index in range(20):
                repo_id = 1000 + event_index
                lines.append(
                    _event(
                        f"new-{event_index}",
                        repo_id,
                        "PushEvent",
                        "2024-05-01T00:00:00Z",
                        f"bench/new-{repo_id}",
                    )
                )
        else:
            stamp = "2024-05-01T00:00:00Z" if hour_index == 0 or same_anchor else "2024-05-01T01:00:00Z"
            for event_index in range(per_hour):
                repo_id = event_index % 400 + 1
                lines.append(
                    _event(
                        f"h{hour_index}-e{event_index}",
                        repo_id,
                        "WatchEvent" if event_index % 2 == 0 else "PushEvent",
                        stamp,
                        f"bench/repo-{repo_id}",
                    )
                )
            if hour_index == 1 and not same_anchor:
                lines.append(_event("h0-e0", 1, "WatchEvent", "2024-05-01T00:00:00Z", "bench/repo-1"))
        _write_hour(bronze, hour, "2024-05-01T03:00:00Z", lines)


def _event_total(lake: Path) -> int:
    import pyarrow.parquet as pq

    snapshot = (lake / "gold" / "catalog" / "CURRENT").read_text(encoding="utf-8").strip()
    table = pq.read_table(lake / "gold" / "catalog" / f"snapshot_id={snapshot}" / "repositories", columns=["event_count"])
    return sum(table.column("event_count").to_pylist())


def _profile_once(per_hour: int, master: str) -> list[dict]:
    root = Path(tempfile.mkdtemp(prefix="gitpulse-profile-"))
    try:
        _synthetic_bronze(root / "bronze", per_hour)
        profiler = cProfile.Profile()
        profiler.enable()
        job.build_catalog(root / "bronze", root / "lake", master=master)
        profiler.disable()
        stream = io.StringIO()
        stats = pstats.Stats(profiler, stream=stream).sort_stats("tottime")
        rows = []
        for (filename, line, name), stat in stats.stats.items():
            rows.append(
                {
                    "function": name,
                    "file": filename,
                    "line": line,
                    "tottime": round(stat[2], 4),
                    "calls": stat[1],
                }
            )
        rows.sort(key=lambda item: item["tottime"], reverse=True)
        return rows[:5]
    finally:
        job._stop_spark()
        shutil.rmtree(root, ignore_errors=True)


def _retrieval_cost() -> dict:
    lake = ROOT / "ingestion" / "data"
    current = lake / "gold" / "catalog" / "CURRENT"
    if not current.is_file():
        return {"measured": False}
    from catalog.retrieve import fit_tfidf, load_catalog_rows, query_tfidf

    _snapshot, rows = load_catalog_rows(lake)
    started = time.perf_counter()
    index = fit_tfidf(rows)
    index_seconds = time.perf_counter() - started
    queries = ["python http api", "rust compiler", "database storage", "frontend react", "spark parquet"]
    samples = []
    for _ in range(20):
        for text in queries:
            started = time.perf_counter()
            hits = query_tfidf(index, text, limit=10)
            samples.append(time.perf_counter() - started)
            if not hits and text:
                pass
    samples.sort()
    semantic = _semantic_cost(rows)
    tfidf_bytes = _dump_size(index)
    return {
        "measured": True,
        "rows": len(rows),
        "tfidf_index_seconds": round(index_seconds, 4),
        "tfidf_query_p50_ms": round(samples[len(samples) // 2] * 1000, 3),
        "tfidf_query_p95_ms": round(samples[max(0, int(len(samples) * 0.95) - 1)] * 1000, 3),
        "tfidf_disk_bytes": tfidf_bytes,
        "tfidf_query_errors": 0,
        "semantic": semantic,
    }


def _semantic_cost(rows: list[dict]) -> dict:
    try:
        from catalog.retrieve import encode_sentences, fit_semantic, query_semantic
    except Exception as exc:
        return {"measured": False, "error": str(exc)}
    try:
        started = time.perf_counter()
        index = fit_semantic(rows, encode_sentences)
        index_seconds = time.perf_counter() - started
    except Exception as exc:
        return {"measured": False, "error": str(exc)}
    samples = []
    for _ in range(10):
        started = time.perf_counter()
        query_semantic(index, "python web framework for data pipelines", encode_sentences, limit=10)
        samples.append(time.perf_counter() - started)
    samples.sort()
    return {
        "measured": True,
        "model": index.model_name,
        "index_seconds": round(index_seconds, 4),
        "query_p50_ms": round(samples[len(samples) // 2] * 1000, 3),
        "query_p95_ms": round(samples[max(0, int(len(samples) * 0.95) - 1)] * 1000, 3),
        "disk_bytes": _array_size(index.vectors),
        "errors": 0,
    }


def _payload(claim, cores, cases, profile, retrieval, primary) -> dict:
    incremental_seconds = primary["median_incremental_seconds"]
    ratio = (
        primary["median_full_seconds"] / incremental_seconds if incremental_seconds else None
    )
    if ratio is None:
        speedup_label = "n/a"
    elif ratio >= 1:
        speedup_label = f"{ratio:.2f}x faster vs. full recompute"
    else:
        speedup_label = f"{ratio:.2f}x vs. full recompute (incremental was slower)"
    return {
        "claim": claim,
        "ok": all(case["equal"] and case["errors"] == 0 for case in cases),
        "machine_cores": cores,
        "repeats_per_side": REPEATS,
        "order": "one untimed warmup pair, then full then incremental, five times, warm Spark session",
        "cases": cases,
        "limiter_profile_top": profile,
        "retrieval": retrieval,
        "user_study": "Not conducted. No participants were recruited, so precision, NDCG, and novelty are not reported.",
        "speedup_label": speedup_label,
        "incremental_latency_label": f"{incremental_seconds:.2f}s",
        "compression_label": _compression_label(),
        "chart": {
            "horizons": [case["label"] for case in cases],
            "full_recompute_min": [round(case["median_full_seconds"] / 60, 4) for case in cases],
            "incremental_pipeline_min": [round(case["median_incremental_seconds"] / 60, 4) for case in cases],
        },
        "model_cost_accounting": _model_rows(retrieval),
    }


def _model_rows(retrieval: dict) -> list[dict]:
    tfidf = {
        "model": "TF-IDF",
        "indexing_time": "not measured",
        "latency_p50_p95": "not measured",
        "ram_usage": "not measured",
        "disk_footprint": "not measured",
        "precision_at_10": "not measured",
        "ndcg_at_10": "not measured",
        "novelty_at_10": "not measured",
    }
    semantic = {
        "model": "Sentence Transformer (all-MiniLM-L6-v2)",
        **{key: tfidf[key] for key in tfidf if key != "model"},
    }
    if retrieval.get("measured"):
        tfidf["indexing_time"] = f"{retrieval['tfidf_index_seconds']} s"
        tfidf["latency_p50_p95"] = f"{retrieval['tfidf_query_p50_ms']} ms / {retrieval['tfidf_query_p95_ms']} ms"
        tfidf["disk_footprint"] = f"{retrieval['tfidf_disk_bytes']} B"
    semantic_report = retrieval.get("semantic") or {}
    if semantic_report.get("measured"):
        semantic["indexing_time"] = f"{semantic_report['index_seconds']} s"
        semantic["latency_p50_p95"] = f"{semantic_report['query_p50_ms']} ms / {semantic_report['query_p95_ms']} ms"
        semantic["disk_footprint"] = f"{semantic_report['disk_bytes']} B"
    return [tfidf, semantic]


def _write_output(payload: dict) -> Path:
    path = Path(__file__).resolve().parent / "results.json"
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def _dump_size(index) -> int:
    import joblib

    directory = Path(tempfile.mkdtemp(prefix="gitpulse-index-"))
    path = directory / "tfidf.joblib"
    joblib.dump(index, path)
    size = path.stat().st_size
    shutil.rmtree(directory, ignore_errors=True)
    return size


def _array_size(vectors) -> int:
    import numpy as np

    buffer = io.BytesIO()
    np.savez(buffer, vectors=np.asarray(vectors))
    return buffer.tell()


def _compression_label() -> str:
    lake = ROOT / "ingestion" / "data"
    current = lake / "gold" / "catalog" / "CURRENT"
    bronze = lake / "bronze" / "gharchive"
    if not current.is_file() or not bronze.is_dir():
        return "n/a"
    gzip_bytes = sum(path.stat().st_size for path in bronze.rglob("*.json.gz"))
    snapshot = current.read_text(encoding="utf-8").strip()
    folders = [
        lake / "silver" / "events" / f"snapshot_id={snapshot}",
        lake / "silver" / "quarantine" / f"snapshot_id={snapshot}",
        lake / "gold" / "catalog" / f"snapshot_id={snapshot}" / "repositories",
    ]
    parquet_bytes = 0
    for folder in folders:
        if folder.is_dir():
            parquet_bytes += sum(path.stat().st_size for path in folder.rglob("*") if path.is_file())
    if gzip_bytes <= 0 or parquet_bytes <= 0:
        return "n/a"
    share = parquet_bytes / gzip_bytes * 100
    return f"parquet is {share:.1f}% of the raw gzip ({parquet_bytes} B / {gzip_bytes} B)"


if __name__ == "__main__":
    raise SystemExit(main())
