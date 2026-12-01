import json
import math
import os
from typing import Any

import numpy as np
from catalog.database import get_db_conn

# Multi-signal event weights (higher weight for genuine developer adoption)
EVENT_WEIGHTS = {
    "stars": 3.0,
    "forks": 2.5,
    "prs": 2.5,
    "issues": 1.5,
    "pushes": 1.0,
}

# Smoothing prior prevents division-by-zero and dampens tiny toy-repo jumps
DEFAULT_ALPHA_PRIOR = float(os.getenv("MOMENTUM_ALPHA_PRIOR", "15.0"))


def compute_weighted_activity(repo: dict[str, Any]) -> float:
    """Computes weighted 24-hour multi-signal activity A(r, t)."""
    return (
        EVENT_WEIGHTS["stars"] * float(repo.get("stars_24h") or 0)
        + EVENT_WEIGHTS["forks"] * float(repo.get("forks_24h") or 0)
        + EVENT_WEIGHTS["prs"] * float(repo.get("prs_24h") or 0)
        + EVENT_WEIGHTS["issues"] * float(repo.get("issues_24h") or 0)
        + EVENT_WEIGHTS["pushes"] * float(repo.get("pushes_24h") or 0)
    )


def estimate_baseline_stats(repo: dict[str, Any]) -> tuple[float, float]:
    """
    Estimates historical daily mean (mu) and standard deviation (sigma).
    Uses prior days in `hourly_history` when available; falls back to `baseline_avg_7d`.
    """
    raw_history = repo.get("hourly_history")
    if isinstance(raw_history, str):
        try:
            raw_history = json.loads(raw_history)
        except json.JSONDecodeError:
            raw_history = []

    if isinstance(raw_history, list) and len(raw_history) >= 3:
        # Exclude the most recent point (today) to form the historical baseline
        prior = np.asarray(raw_history[:-1], dtype=np.float64)
        # Scale star-only history by star weight so units match weighted activity
        prior_weighted = prior * EVENT_WEIGHTS["stars"]
        mu = float(np.mean(prior_weighted))
        sigma = float(np.std(prior_weighted))
        return mu, sigma

    baseline_avg = float(repo.get("baseline_avg_7d") or 0.0) * EVENT_WEIGHTS["stars"]
    sigma_fallback = math.sqrt(max(baseline_avg, 0.0))
    return baseline_avg, sigma_fallback


def compute_smoothed_zscore(
    repo: dict[str, Any],
    alpha_prior: float = DEFAULT_ALPHA_PRIOR,
) -> float:
    """
    Computes smoothed Momentum Z-Score:
        Z = (Activity_24h - mu_7d) / (sigma_7d + alpha_prior)
    """
    activity = compute_weighted_activity(repo)
    mu, sigma = estimate_baseline_stats(repo)
    z_score = (activity - mu) / (sigma + alpha_prior)
    return round(float(z_score), 2)


def get_active_repositories(conn) -> tuple[str, list[dict[str, Any]]]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT snapshot_id FROM catalog_snapshots WHERE is_active = TRUE LIMIT 1;"
        )
        snap = cur.fetchone()
        if not snap:
            raise RuntimeError("No active catalog snapshot found in catalog_snapshots.")

        snapshot_id = snap["snapshot_id"]
        cur.execute(
            """
            SELECT
                repo_name, stars_24h, forks_24h, issues_24h, prs_24h,
                pushes_24h, baseline_avg_7d, hourly_history
            FROM repositories_gold
            WHERE snapshot_id = %s
            ORDER BY repo_name ASC;
            """,
            (snapshot_id,),
        )
        repos = cur.fetchall()

    if not repos:
        raise RuntimeError(f"Snapshot {snapshot_id} contains no repositories.")
    return snapshot_id, repos


def score_and_update_snapshot() -> dict[str, Any]:
    with get_db_conn() as conn:
        snapshot_id, repos = get_active_repositories(conn)

        scored = []
        for repo in repos:
            z = compute_smoothed_zscore(repo)
            scored.append((z, snapshot_id, repo["repo_name"]))

        with conn.cursor() as cur:
            cur.executemany(
                """
                UPDATE repositories_gold
                SET momentum_z_score = %s
                WHERE snapshot_id = %s AND repo_name = %s;
                """,
                scored,
            )
        conn.commit()

    top5 = sorted(
        [{"repo_name": name, "momentum_z_score": z} for z, _, name in scored],
        key=lambda x: x["momentum_z_score"],
        reverse=True,
    )[:5]

    return {
        "snapshot_id": snapshot_id,
        "repositories_scored": len(scored),
        "alpha_prior": DEFAULT_ALPHA_PRIOR,
        "top_5_momentum": top5,
    }


def main():
    summary = score_and_update_snapshot()
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
