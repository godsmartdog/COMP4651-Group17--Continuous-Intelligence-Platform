"""Publish a validated local Gold snapshot and its indexes to PostgreSQL."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from psycopg2.extras import Json, execute_values

from catalog.database import get_db_conn
from ml_models.build_retrieval_indexes import (
    build_snapshot_indexes,
    load_and_persist_embedding_model,
    load_gold_parquet,
)


_ADVISORY_LOCK_KEY = (18256, 21836)
_TAG_RULES = (
    ("quant-finance", ("finance", "trading", "backtest", "quant")),
    ("ai-llm", ("ai", "llm", "machine-learning", "inference", "neural")),
    ("data-spark", ("spark", "data", "lakehouse", "parquet", "streaming")),
    ("python", ("python", "jupyter")),
    ("rust-systems", ("rust", "compiler", "systems", "ebpf")),
    ("typescript-web", ("typescript", "javascript", "react", "web", "node")),
    ("cloud-go", ("cloud", "kubernetes", "docker", "golang", "ebpf")),
    ("devtools", ("cli", "package-manager", "build-tool", "developer-tools")),
)


def _contains_any(text: str, keywords: tuple[str, ...]) -> bool:
    return any(keyword in text for keyword in keywords)


def serving_rows(gold_rows: list[dict]) -> list[dict]:
    """Map Gold parquet records into the API's PostgreSQL repository contract."""
    mapped = []
    for row in gold_rows:
        repo_id = int(row["repo_id"])
        repo_name = str(row.get("full_name") or f"repository/{repo_id}")
        topics = [str(topic) for topic in (row.get("topics") or []) if topic]
        language = row.get("language")
        searchable_text = " ".join(
            [repo_name, str(row.get("description") or ""), str(language or ""), *topics]
        ).lower()
        tags = [
            tag
            for tag, keywords in _TAG_RULES
            if _contains_any(searchable_text, keywords)
        ]
        mapped.append({
            "repo_name": repo_name,
            "description": row.get("description"),
            "language": language,
            "topics": topics,
            "semantic_concepts": topics,
            "repo_created_at": row.get("repo_created_at"),
            "is_newly_created": bool(row.get("is_newly_created")),
            "tags": tags,
            "stars_24h": int(row.get("window_24h_watch_count") or 0),
            "forks_24h": int(row.get("window_24h_fork_count") or 0),
            "issues_24h": int(row.get("window_24h_issues_count") or 0),
            "prs_24h": int(row.get("window_24h_pull_request_count") or 0),
            "pushes_24h": int(row.get("window_24h_push_count") or 0),
            "baseline_avg_7d": float(row.get("baseline_avg_7d") or 0.0),
            "momentum_z_score": float(row.get("momentum_z_score") or 0.0),
            "ml_cluster": str(row.get("ml_cluster") or "Steady"),
            "hourly_history": [int(count) for count in (row.get("hourly_history") or [])],
        })

    mapped.sort(key=lambda row: (-row["momentum_z_score"], row["repo_name"]))
    for rank, row in enumerate(mapped, start=1):
        row["rank_order"] = rank
    names = [row["repo_name"] for row in mapped]
    if not mapped:
        raise ValueError("Refusing to publish an empty Gold snapshot.")
    if len(set(names)) != len(names):
        raise ValueError("Gold snapshot contains duplicate repository names.")
    return mapped


def _repository_values(snapshot_id: str, repositories: list[dict]):
    for repo in repositories:
        yield (
            snapshot_id,
            repo["repo_name"],
            repo["description"],
            repo["language"],
            repo["topics"],
            repo["semantic_concepts"],
            repo["repo_created_at"],
            repo["is_newly_created"],
            repo["tags"],
            repo["stars_24h"],
            repo["forks_24h"],
            repo["issues_24h"],
            repo["prs_24h"],
            repo["pushes_24h"],
            repo["baseline_avg_7d"],
            repo["momentum_z_score"],
            repo["ml_cluster"],
            Json(repo["hourly_history"]),
            repo["rank_order"],
        )


def publish_snapshot(
    snapshot_id: str,
    repositories: list[dict],
    *,
    events_processed: int,
    tfidf_index_path: str,
    embed_index_path: str,
    incr_runtime_min: float = 0.0,
) -> None:
    """Insert a complete candidate and switch the active pointer in one transaction."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+", snapshot_id):
        raise ValueError(f"Unsafe snapshot_id: {snapshot_id!r}")
    if not repositories:
        raise ValueError("Refusing to publish an empty Gold snapshot.")
    if not tfidf_index_path or not embed_index_path:
        raise ValueError("Both retrieval index paths are required for publication.")
    if events_processed <= 0 or incr_runtime_min < 0:
        raise ValueError("Snapshot event count must be positive and runtime must be non-negative.")
    repo_names = [repo["repo_name"] for repo in repositories]
    if len(set(repo_names)) != len(repo_names):
        raise ValueError("Snapshot contains duplicate repository names.")

    with get_db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s, %s);", _ADVISORY_LOCK_KEY)
            cur.execute(
                "UPDATE catalog_snapshots SET is_active = FALSE WHERE is_active = TRUE;"
            )
            cur.execute(
                """
                INSERT INTO catalog_snapshots (
                    snapshot_id, published_at, is_active, events_processed,
                    repos_indexed, bot_filtered_pct, incr_runtime_min,
                    tfidf_index_path, embed_index_path
                ) VALUES (%s, %s, FALSE, %s, %s, 0, %s, %s, %s)
                ON CONFLICT (snapshot_id) DO UPDATE SET
                    published_at = EXCLUDED.published_at,
                    is_active = FALSE,
                    events_processed = EXCLUDED.events_processed,
                    repos_indexed = EXCLUDED.repos_indexed,
                    bot_filtered_pct = EXCLUDED.bot_filtered_pct,
                    incr_runtime_min = EXCLUDED.incr_runtime_min,
                    tfidf_index_path = EXCLUDED.tfidf_index_path,
                    embed_index_path = EXCLUDED.embed_index_path;
                """,
                (
                    snapshot_id,
                    datetime.now(timezone.utc),
                    events_processed,
                    len(repositories),
                    incr_runtime_min,
                    tfidf_index_path,
                    embed_index_path,
                ),
            )
            cur.execute(
                "DELETE FROM repositories_gold WHERE snapshot_id = %s;",
                (snapshot_id,),
            )
            execute_values(
                cur,
                """
                INSERT INTO repositories_gold (
                    snapshot_id, repo_name, description, language, topics,
                    semantic_concepts, repo_created_at, is_newly_created, tags,
                    stars_24h, forks_24h, issues_24h, prs_24h, pushes_24h,
                    baseline_avg_7d, momentum_z_score, ml_cluster,
                    hourly_history, rank_order
                ) VALUES %s
                """,
                _repository_values(snapshot_id, repositories),
                page_size=1000,
            )
            cur.execute(
                "SELECT COUNT(*) AS repo_count FROM repositories_gold WHERE snapshot_id = %s;",
                (snapshot_id,),
            )
            if int(cur.fetchone()["repo_count"]) != len(repositories):
                raise RuntimeError("Published repository count does not match candidate Gold rows.")
            cur.execute(
                "UPDATE catalog_snapshots SET is_active = TRUE WHERE snapshot_id = %s;",
                (snapshot_id,),
            )
            if cur.rowcount != 1:
                raise RuntimeError(f"Could not activate candidate snapshot {snapshot_id}.")


def _snapshot_id_from_current(lake_root: Path) -> str:
    current = lake_root / "gold" / "catalog" / "CURRENT"
    if not current.is_file():
        raise FileNotFoundError(f"Gold CURRENT pointer does not exist: {current}")
    snapshot_id = current.read_text(encoding="utf-8").strip()
    if not snapshot_id:
        raise ValueError(f"Gold CURRENT pointer is empty: {current}")
    return snapshot_id


def publish_from_lake(
    lake_root: Path | str,
    snapshot_id: str | None = None,
    incr_runtime_min: float = 0.0,
) -> dict[str, object]:
    lake = Path(lake_root).resolve()
    selected_id = snapshot_id or _snapshot_id_from_current(lake)
    if not re.fullmatch(r"[A-Za-z0-9._-]+", selected_id):
        raise ValueError(f"Unsafe snapshot_id: {selected_id!r}")
    snapshot_dir = lake / "gold" / "catalog" / f"snapshot_id={selected_id}"
    quality_path = snapshot_dir / "quality.json"
    if not quality_path.is_file():
        raise FileNotFoundError(f"Validated Gold quality report does not exist: {quality_path}")
    quality = json.loads(quality_path.read_text(encoding="utf-8"))
    checks = quality.get("checks")
    if quality.get("snapshot_id") != selected_id or not isinstance(checks, dict):
        raise ValueError("Gold quality report does not match requested snapshot.")
    if not checks or any(not value for value in checks.values()):
        raise ValueError("Gold quality report contains failed or missing checks.")

    gold_path = snapshot_dir / "repositories"
    serving = serving_rows(load_gold_parquet(gold_path))
    model = load_and_persist_embedding_model()
    tfidf_path, embed_path, manifest = build_snapshot_indexes(selected_id, serving, model)
    publish_snapshot(
        selected_id,
        serving,
        events_processed=int(quality["silver_rows"]),
        tfidf_index_path=tfidf_path,
        embed_index_path=embed_path,
        incr_runtime_min=incr_runtime_min,
    )
    return {
        "snapshot_id": selected_id,
        "repository_count": len(serving),
        "events_processed": int(quality["silver_rows"]),
        "tfidf_index_path": tfidf_path,
        "embed_index_path": embed_path,
        "embedding_shape": manifest["embedding_shape"],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Build retrieval indexes and atomically publish a validated Gold snapshot to PostgreSQL."
    )
    parser.add_argument("--lake-root", required=True)
    parser.add_argument("--snapshot-id")
    parser.add_argument(
        "--incr-runtime-min",
        type=float,
        default=0.0,
        help="Measured incremental pipeline runtime in minutes; 0 means not recorded.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = publish_from_lake(
            args.lake_root,
            snapshot_id=args.snapshot_id,
            incr_runtime_min=args.incr_runtime_min,
        )
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
