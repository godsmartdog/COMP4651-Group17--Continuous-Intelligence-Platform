import json
import os
import pickle
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.cluster import KMeans
from sklearn.ensemble import IsolationForest
from sklearn.metrics import silhouette_score
from sklearn.preprocessing import StandardScaler

from catalog.database import get_db_conn

DEFAULT_LAKEHOUSE_DIR = Path(__file__).resolve().parents[2] / "data_lakehouse"
DATA_LAKEHOUSE_DIR = Path(os.getenv("DATA_LAKEHOUSE_DIR", DEFAULT_LAKEHOUSE_DIR)).resolve()
CLUSTER_MODEL_DIR = DATA_LAKEHOUSE_DIR / "models" / "repo_clustering"

FEATURE_NAMES = [
    "log_stars_24h",
    "log_forks_24h",
    "log_prs_24h",
    "log_issues_24h",
    "log_pushes_24h",
    "push_to_star_ratio",
    "momentum_z_score",
]


def build_feature_matrix(repos: list[dict[str, Any]]) -> np.ndarray:
    """Builds a 7-dimensional behavioral feature matrix for Isolation Forest & K-Means."""
    rows = []
    for r in repos:
        stars = max(0.0, float(r.get("stars_24h") or 0.0))
        forks = max(0.0, float(r.get("forks_24h") or 0.0))
        prs = max(0.0, float(r.get("prs_24h") or 0.0))
        issues = max(0.0, float(r.get("issues_24h") or 0.0))
        pushes = max(0.0, float(r.get("pushes_24h") or 0.0))
        z_score = float(r.get("momentum_z_score") or 0.0)

        # High push-to-star ratio catches automated CI/mirror commit spam
        push_to_star_ratio = pushes / (stars + 1.0)

        rows.append([
            np.log1p(stars),
            np.log1p(forks),
            np.log1p(prs),
            np.log1p(issues),
            np.log1p(pushes),
            np.log1p(push_to_star_ratio),
            z_score,
        ])
    return np.asarray(rows, dtype=np.float64)


def train_and_label_repositories(
    repos: list[dict[str, Any]],
    contamination: float = 0.12,
    random_state: int = 42,
) -> tuple[list[str], dict[str, Any], dict[str, Any]]:
    """
    Stage 1: IsolationForest flags statistical outliers (Viral Breakout vs. Bot Anomaly).
    Stage 2: KMeans clusters normal repositories into deterministic momentum tiers.
    """
    n_repos = len(repos)
    if n_repos == 0:
        raise ValueError("Cannot train clustering models on an empty repository list.")

    X_raw = build_feature_matrix(repos)
    scaler = StandardScaler()
    X_scaled = scaler.fit_transform(X_raw)

    # Guard for tiny test snapshots (< 4 repos)
    if n_repos < 4:
        labels = [
            "Viral Breakout" if float(r.get("momentum_z_score") or 0) >= 10 else "High Momentum"
            for r in repos
        ]
        bundle = {"scaler": scaler, "iso_forest": None, "kmeans": None, "feature_names": FEATURE_NAMES}
        metrics = {"silhouette_score": None, "anomalies_detected": 0, "n_clusters": 0}
        return labels, bundle, metrics

    # 1. Isolation Forest for Anomaly Detection
    effective_contamination = min(max(contamination, 0.02), 0.25)
    iso_forest = IsolationForest(
        n_estimators=150,
        contamination=effective_contamination,
        random_state=random_state,
    )
    iso_preds = iso_forest.fit_predict(X_scaled)  # -1 = anomaly, 1 = normal

    # Median Z-score & push-to-star ratio to separate Viral Breakouts from Bot Spam
    z_scores = X_raw[:, 6]
    median_z = float(np.median(z_scores))

    labels = [""] * n_repos
    normal_indices = []
    anomalies = []

    for i, pred in enumerate(iso_preds):
        if pred == -1:
            stars = float(repos[i].get("stars_24h") or 0.0)
            pushes = float(repos[i].get("pushes_24h") or 0.0)
            push_star_ratio = pushes / (stars + 1.0)

            # Bot/spam anomaly: extreme commits relative to stars & weak Z-velocity
            if push_star_ratio >= 3.0 and z_scores[i] <= max(median_z, 3.0):
                labels[i] = "Bot Anomaly"
            else:
                labels[i] = "Viral Breakout"
            anomalies.append({"repo_name": repos[i]["repo_name"], "label": labels[i]})
        else:
            normal_indices.append(i)

    # 2. K-Means Clustering on non-anomalous repositories
    n_normal = len(normal_indices)
    n_clusters = min(3, n_normal)
    kmeans = None
    sil_score = None

    if n_clusters >= 2:
        X_normal = X_scaled[normal_indices]
        kmeans = KMeans(n_clusters=n_clusters, n_init=10, random_state=random_state)
        cluster_ids = kmeans.fit_predict(X_normal)

        # Rank cluster IDs deterministically by mean Momentum Z-Score (highest -> lowest)
        cluster_z_means = {}
        for cid in range(n_clusters):
            member_positions = [normal_indices[idx] for idx, c in enumerate(cluster_ids) if c == cid]
            cluster_z_means[cid] = float(np.mean(z_scores[member_positions]))

        sorted_cids = sorted(cluster_z_means.keys(), key=lambda c: cluster_z_means[c], reverse=True)
        tier_names = ["High Momentum", "Steady", "Quiet"]
        cid_to_label = {cid: tier_names[rank] for rank, cid in enumerate(sorted_cids)}

        for local_idx, global_idx in enumerate(normal_indices):
            labels[global_idx] = cid_to_label[int(cluster_ids[local_idx])]

        if n_normal > n_clusters:
            sil_score = round(float(silhouette_score(X_normal, cluster_ids)), 4)
    else:
        for global_idx in normal_indices:
            labels[global_idx] = "Steady"

    bundle = {
        "feature_names": FEATURE_NAMES,
        "scaler": scaler,
        "iso_forest": iso_forest,
        "kmeans": kmeans,
    }
    metrics = {
        "n_clusters": n_clusters,
        "silhouette_score": sil_score,
        "anomalies_detected": len(anomalies),
        "anomalies": anomalies[:10],
    }
    return labels, bundle, metrics


def save_model_bundle_atomically(snapshot_id: str, bundle: dict[str, Any]) -> str:
    CLUSTER_MODEL_DIR.mkdir(parents=True, exist_ok=True)
    final_path = CLUSTER_MODEL_DIR / f"{snapshot_id}.pkl"

    with tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=".cluster-model-",
        suffix=".pkl",
        dir=CLUSTER_MODEL_DIR,
        delete=False,
    ) as tmp:
        pickle.dump(bundle, tmp, protocol=pickle.HIGHEST_PROTOCOL)
        temp_path = Path(tmp.name)

    os.replace(temp_path, final_path)
    return final_path.relative_to(DATA_LAKEHOUSE_DIR).as_posix()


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
                repo_name, stars_24h, forks_24h, issues_24h,
                prs_24h, pushes_24h, momentum_z_score, is_newly_created
            FROM repositories_gold
            WHERE snapshot_id = %s
            ORDER BY momentum_z_score DESC, repo_name ASC;
            """,
            (snapshot_id,),
        )
        repos = cur.fetchall()

    if not repos:
        raise RuntimeError(f"Snapshot {snapshot_id} contains no repositories.")
    return snapshot_id, repos


def run_clustering_pipeline() -> dict[str, Any]:
    with get_db_conn() as conn:
        snapshot_id, repos = get_active_repositories(conn)
        labels, bundle, metrics = train_and_label_repositories(repos)
        artifact_path = save_model_bundle_atomically(snapshot_id, bundle)

        updates = [
            (label, snapshot_id, repo["repo_name"])
            for label, repo in zip(labels, repos)
        ]
        with conn.cursor() as cur:
            cur.executemany(
                """
                UPDATE repositories_gold
                SET ml_cluster = %s
                WHERE snapshot_id = %s AND repo_name = %s;
                """,
                updates,
            )
        conn.commit()

    return {
        "snapshot_id": snapshot_id,
        "repositories_clustered": len(repos),
        "cluster_distribution": dict(Counter(labels)),
        "artifact_path": artifact_path,
        **metrics,
    }


def main():
    summary = run_clustering_pipeline()
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
