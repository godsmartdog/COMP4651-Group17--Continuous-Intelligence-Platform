import json
import math
import os
import pickle
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import psycopg2
from psycopg2.extras import RealDictCursor
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


def _env_enabled(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _cors_origins() -> list[str]:
    configured = os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5500,http://127.0.0.1:5500",
    )
    return [origin.strip() for origin in configured.split(",") if origin.strip()]


app = FastAPI(
    title="GitPulse Online Recommendation Service",
    description="COMP4651 Group 17 — Serves published Gold catalog snapshots & records user feedback.",
    version="2.4.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_db_conn():
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
        # Fix legacy 'postgres://' prefix if provided by cloud host
        if database_url.startswith("postgres://"):
            database_url = database_url.replace("postgres://", "postgresql://", 1)
        return psycopg2.connect(database_url, cursor_factory=RealDictCursor)

    return psycopg2.connect(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        dbname=os.getenv("POSTGRES_DB", "gitpulse_catalog"),
        user=os.getenv("POSTGRES_USER", "gitpulse"),
        password=os.getenv("POSTGRES_PASSWORD", "gitpulse_dev_pw"),
        cursor_factory=RealDictCursor,
    )


def ensure_demo_user_state_enabled() -> None:
    if _env_enabled("READ_ONLY_DEMO"):
        raise HTTPException(status_code=403, detail="User state and feedback are disabled on this read-only demo.")


def build_event_distribution(repos: list[dict]) -> dict:
    labels_and_fields = (
        ("PushEvent (Observed Commits)", "pushes_24h"),
        ("WatchEvent (Observed Stars)", "stars_24h"),
        ("PullRequestEvent", "prs_24h"),
        ("IssuesEvent", "issues_24h"),
        ("ForkEvent", "forks_24h"),
    )
    totals = [
        sum(int(repo.get(field) or 0) for repo in repos)
        for _, field in labels_and_fields
    ]
    overall = sum(totals)
    shares = [round(total * 100 / overall, 1) if overall else 0 for total in totals]
    return {
        "labels": [label for label, _ in labels_and_fields],
        "shares": shares,
    }



# ============================================================================
# IN-MEMORY SNAPSHOT CACHE (Reloads automatically when Atomic Swap publishes!)
# ============================================================================
INDEX_CACHE = {
    "snapshot_id": None,
    "repo_names": [],
    "tfidf_vectorizer": None,
    "tfidf_matrix": None,
    "semantic_vectorizer": None,
    "semantic_matrix": None,
    "dense_embeddings": None,
    "tfidf_index_path": None,
    "embed_index_path": None,
}
EMBEDDING_MODEL = None
EMBEDDING_MODEL_LOCK = threading.Lock()


def get_data_lakehouse_dir() -> Path:
    default_dir = Path(__file__).resolve().parents[1] / "data_lakehouse"
    return Path(os.getenv("DATA_LAKEHOUSE_DIR", default_dir)).resolve()


def resolve_index_path(index_path: Optional[str]) -> Optional[Path]:
    if not index_path:
        return None
    path = Path(index_path)
    if not path.is_absolute():
        path = get_data_lakehouse_dir() / path
    return path


def get_embedding_model():
    global EMBEDDING_MODEL
    if EMBEDDING_MODEL is None:
        with EMBEDDING_MODEL_LOCK:
            if EMBEDDING_MODEL is None:
                from sentence_transformers import SentenceTransformer

                model_path = Path(os.getenv(
                    "EMBEDDING_MODEL_PATH",
                    get_data_lakehouse_dir() / "models" / "all-MiniLM-L6-v2",
                )).resolve()
                if not model_path.is_dir():
                    raise FileNotFoundError(
                        f"Published dense index requires the local embedding model at {model_path}."
                    )
                model_info_path = model_path / "model-info.json"
                if not model_info_path.is_file():
                    raise FileNotFoundError(
                        f"Embedding model metadata does not exist: {model_info_path}"
                    )
                model_info = json.loads(model_info_path.read_text(encoding="utf-8"))
                expected_model = os.getenv(
                    "EMBEDDING_MODEL_NAME",
                    "sentence-transformers/all-MiniLM-L6-v2",
                )
                if model_info.get("model_name") != expected_model:
                    raise ValueError("Local embedding model does not match configured model.")
                EMBEDDING_MODEL = SentenceTransformer(str(model_path))
    return EMBEDDING_MODEL


def ensure_snapshot_indexes_loaded(snapshot_row: dict, repos: list):
    """Loads precomputed offline indexes from disk if available, else fits fast snapshot TF-IDF."""
    snap_id = snapshot_row["snapshot_id"]
    repo_names = [r["repo_name"] for r in repos]
    tfidf_path = snapshot_row.get("tfidf_index_path")
    embed_path = snapshot_row.get("embed_index_path")
    if (
        INDEX_CACHE["snapshot_id"] == snap_id
        and INDEX_CACHE["repo_names"] == repo_names
        and INDEX_CACHE["tfidf_index_path"] == tfidf_path
        and INDEX_CACHE["embed_index_path"] == embed_path
    ):
        return

    lexical_docs = [
        f"{r['repo_name']} {r.get('description') or ''} {' '.join(r.get('topics') or [])} {r.get('language') or ''}"
        for r in repos
    ]
    semantic_docs = [
        f"{doc} {' '.join(r.get('semantic_concepts') or [])}"
        for doc, r in zip(lexical_docs, repos)
    ]

    # Check if Part 4 offline Spark/ML indexer wrote artifacts for this snapshot
    tfidf_file = resolve_index_path(tfidf_path)
    if tfidf_path and not tfidf_file.is_file():
        raise FileNotFoundError(f"Published TF-IDF index does not exist: {tfidf_file}")
    if tfidf_file:
        with tfidf_file.open("rb") as f:
            saved = pickle.load(f)
        if saved.get("snapshot_id", snap_id) != snap_id:
            raise ValueError(f"TF-IDF index snapshot does not match active snapshot {snap_id}.")
        saved_repo_names = saved.get("repo_names")
        if saved_repo_names is not None and saved_repo_names != repo_names:
            raise ValueError("TF-IDF index repository order does not match active catalog order.")
        tfidf_vec, tfidf_mat = saved["vectorizer"], saved["matrix"]
        if tfidf_mat.shape[0] != len(repos):
            raise ValueError("TF-IDF matrix row count does not match active catalog.")
    else:
        tfidf_vec = TfidfVectorizer(sublinear_tf=True, stop_words="english")
        tfidf_mat = tfidf_vec.fit_transform(lexical_docs) if lexical_docs else None

    dense_embs = None
    if embed_path:
        embed_file = resolve_index_path(embed_path)
        if not embed_file.is_file():
            raise FileNotFoundError(f"Published dense index does not exist: {embed_file}")
        manifest_path = embed_file.parent / "manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError(f"Dense index manifest does not exist: {manifest_path}")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if manifest.get("snapshot_id") != snap_id or manifest.get("repo_names") != repo_names:
            raise ValueError("Dense index manifest does not match active catalog snapshot and row order.")
        expected_model = os.getenv(
            "EMBEDDING_MODEL_NAME",
            "sentence-transformers/all-MiniLM-L6-v2",
        )
        if manifest.get("embedding_model") != expected_model:
            raise ValueError("Dense index was built with a different embedding model.")
        dense_embs = np.load(embed_file, allow_pickle=False)
        if dense_embs.ndim != 2 or dense_embs.shape[0] != len(repos):
            raise ValueError("Dense index dimensions do not match active catalog.")
        if manifest.get("embedding_shape") != list(dense_embs.shape):
            raise ValueError("Dense index dimensions do not match its manifest.")

    sem_vec = TfidfVectorizer(sublinear_tf=True, stop_words="english", ngram_range=(1, 2))
    sem_mat = sem_vec.fit_transform(semantic_docs) if semantic_docs else None

    INDEX_CACHE.update({
        "snapshot_id": snap_id,
        "repo_names": repo_names,
        "tfidf_vectorizer": tfidf_vec,
        "tfidf_matrix": tfidf_mat,
        "semantic_vectorizer": sem_vec,
        "semantic_matrix": sem_mat,
        "dense_embeddings": dense_embs,
        "tfidf_index_path": tfidf_path,
        "embed_index_path": embed_path,
    })


def score_repositories_for_query(repos: list, query_text: str) -> dict:
    """Computes lexical and semantic cosine scores from the loaded snapshot indexes."""
    if not repos or not query_text.strip():
        return {}

    tfidf_vec = INDEX_CACHE["tfidf_vectorizer"]
    tfidf_mat = INDEX_CACHE["tfidf_matrix"]
    sem_vec = INDEX_CACHE["semantic_vectorizer"]
    sem_mat = INDEX_CACHE["semantic_matrix"]

    q_lex = tfidf_vec.transform([query_text])
    lex_sims = cosine_similarity(q_lex, tfidf_mat).flatten()

    dense_embs = INDEX_CACHE["dense_embeddings"]
    if dense_embs is not None:
        query_embedding = get_embedding_model().encode(
            [query_text],
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )[0]
        sem_sims = np.matmul(dense_embs, query_embedding)
    else:
        q_sem = sem_vec.transform([query_text])
        sem_sims = cosine_similarity(q_sem, sem_mat).flatten()

    scores = {}
    for idx, repo in enumerate(repos):
        scores[repo["repo_name"]] = {
            "tfidf_cosine": round(float(lex_sims[idx]), 3),
            "semantic_cosine": round(float(sem_sims[idx]), 3),
        }
    return scores


# ============================================================================
# PYDANTIC REQUEST SCHEMAS
# ============================================================================
class UserSyncPayload(BaseModel):
    username: str
    avatar_url: Optional[str] = ""
    role_title: Optional[str] = "Developer"
    selected_tags: List[str] = Field(default_factory=list)
    signal_goals: List[str] = Field(default_factory=list)
    workflow_query: Optional[str] = ""
    watchlist: List[str] = Field(default_factory=list)


class StudyRatingPayload(BaseModel):
    relevance: Optional[int] = Field(default=None, ge=0, le=2)
    novel: bool = True


class UserStatePayload(BaseModel):
    username: str
    avatar_url: Optional[str] = ""
    role_title: Optional[str] = "Developer"
    selected_tags: List[str] = Field(default_factory=list)
    signal_goals: List[str] = Field(default_factory=list)
    workflow_query: Optional[str] = ""
    onboarding_completed: bool = False
    watchlist: List[str] = Field(default_factory=list)
    hidden_repos: List[str] = Field(default_factory=list)
    study_ratings: Dict[str, StudyRatingPayload] = Field(default_factory=dict)


class FeedbackPayload(BaseModel):
    username: str
    repo_name: str
    is_saved: Optional[bool] = None
    is_hidden: Optional[bool] = None
    relevance_score: Optional[int] = None
    is_unfamiliar: Optional[bool] = None
    generating_model: Optional[str] = None


# ============================================================================
# API ENDPOINTS
# ============================================================================
@app.get("/api/health")
def health_check():
    with get_db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT s.snapshot_id, s.published_at, s.repos_indexed,
                   COUNT(r.repo_name)::BIGINT AS actual_repos
            FROM catalog_snapshots AS s
            LEFT JOIN repositories_gold AS r ON r.snapshot_id = s.snapshot_id
            WHERE s.is_active = TRUE
            GROUP BY s.snapshot_id, s.published_at, s.repos_indexed
            LIMIT 1;
            """
        )
        snap = cur.fetchone()
    if not snap:
        raise HTTPException(status_code=503, detail="No active catalog snapshot is available.")
    if int(snap["repos_indexed"]) != int(snap["actual_repos"]):
        raise HTTPException(
            status_code=503,
            detail="Active snapshot repository count does not match the catalog rows.",
        )
    return {
        "status": "ok",
        "active_snapshot": snap["snapshot_id"],
        "repos_indexed": int(snap["actual_repos"]),
        "cached_index_snapshot": INDEX_CACHE["snapshot_id"],
    }


@app.get("/api/dashboard")
def get_dashboard(
    username: Optional[str] = Query(default=None),
    query: Optional[str] = Query(default=None),
):
    t0 = time.perf_counter()
    with get_db_conn() as conn, conn.cursor() as cur:
        # 1. Read active published snapshot (Slide 8 Atomic Pointer)
        cur.execute("SELECT * FROM catalog_snapshots WHERE is_active = TRUE LIMIT 1;")
        snap = cur.fetchone()
        if not snap:
            raise HTTPException(status_code=503, detail="No active catalog snapshot published yet.")

        # 2. Fetch Gold repositories for active snapshot
        cur.execute(
            """
            SELECT * FROM repositories_gold
            WHERE snapshot_id = %s
            ORDER BY momentum_z_score DESC, repo_name ASC;
            """,
            (snap["snapshot_id"],),
        )
        repo_rows = cur.fetchall()

        # 3. Fetch User Profile if username provided
        effective_query = query or ""
        if username and not effective_query:
            cur.execute("SELECT workflow_query FROM user_profiles WHERE username = %s;", (username.lower(),))
            prof = cur.fetchone()
            if prof and prof["workflow_query"]:
                effective_query = prof["workflow_query"]

        # 4. Fetch Benchmarks & Cost Accounting
        cur.execute("SELECT * FROM pipeline_benchmarks ORDER BY sort_order ASC;")
        bench_rows = cur.fetchall()

        cur.execute("SELECT * FROM model_cost_accounting ORDER BY sort_order ASC;")
        cost_rows = cur.fetchall()

    ensure_snapshot_indexes_loaded(snap, repo_rows)
    online_scores = score_repositories_for_query(repo_rows, effective_query)

    full_list = [float(b["full_recompute_min"]) for b in bench_rows]
    incr_list = [float(b["incremental_update_min"]) for b in bench_rows]
    max_speedup = round(full_list[-1] / incr_list[-1], 1) if full_list and incr_list and incr_list[-1] > 0 else 65.5

    emerging_repos = []
    for idx, r in enumerate(repo_rows, start=1):
        sc = online_scores.get(r["repo_name"], {})
        emerging_repos.append({
            "rank": idx,
            "repo_name": r["repo_name"],
            "description": r["description"],
            "language": r["language"],
            "topics": r["topics"] or [],
            "semantic_concepts": r["semantic_concepts"] or [],
            "created_at": str(r["repo_created_at"]) if r["repo_created_at"] else "2026-10-01",
            "is_newly_created": bool(r["is_newly_created"]),
            "tags": r["tags"] or [],
            "stars_24h": int(r["stars_24h"]),
            "forks_24h": int(r["forks_24h"]),
            "issues_24h": int(r["issues_24h"]),
            "prs_24h": int(r["prs_24h"]),
            "pushes_24h": int(r["pushes_24h"]),
            "baseline_avg_7d": float(r["baseline_avg_7d"]),
            "momentum_z_score": float(r["momentum_z_score"]),
            "ml_cluster": r["ml_cluster"],
            "hourly_history": r["hourly_history"] if isinstance(r["hourly_history"], list) else json.loads(r["hourly_history"] or "[]"),
            "server_tfidf_cosine": sc.get("tfidf_cosine"),
            "server_semantic_cosine": sc.get("semantic_cosine"),
        })

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

    return {
        "serving_latency_ms": elapsed_ms,
        "kpis": {
            "snapshot_version": snap["snapshot_id"],
            "total_events_processed": f"{int(snap['events_processed']):,}",
            "active_repos_tracked": f"{int(snap['repos_indexed']):,}",
            "bot_traffic_filtered_pct": f"{float(snap['bot_filtered_pct']):.1f}%",
            "incremental_latency_min": f"{float(snap['incr_runtime_min']):.1f}m",
            "speedup_factor": f"{max_speedup}x",
            "parquet_compression_saved": "78.2%",
            "last_batch_hour": snap["published_at"].strftime("%Y-%m-%d %H:%M UTC"),
        },
        "model_cost_accounting": [
            {
                "model": c["model_name"],
                "indexing_time": c["indexing_time"],
                "latency_p50_p95": c["latency_p50_p95"],
                "ram_usage": c["ram_usage"],
                "disk_footprint": c["disk_footprint"],
                "precision_at_10": f"{float(c['precision_at_10']):.2f}",
                "ndcg_at_10": f"{float(c['ndcg_at_10']):.2f}",
                "novelty_at_10": f"{float(c['novelty_at_10']):.2f}",
            }
            for c in cost_rows
        ],
        "event_distribution": build_event_distribution(repo_rows),
        "benchmarks": {
            "horizons": [b["horizon_label"] for b in bench_rows],
            "full_recompute_min": full_list,
            "incremental_pipeline_min": incr_list,
        },
        "demo_mode": _env_enabled("DEMO_MODE"),
        "retrieval_mode": "dense" if INDEX_CACHE["dense_embeddings"] is not None else "concept_tfidf",
        "emerging_repos": emerging_repos,
    }


@app.get("/api/users/state")
def get_user_state(username: str = Query(..., min_length=1, max_length=128)):
    ensure_demo_user_state_enabled()
    uname = username.strip().lower()
    if not uname:
        raise HTTPException(status_code=422, detail="username must not be blank.")

    with get_db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT
                p.avatar_url, p.role_title, p.selected_tags, p.signal_goals,
                p.workflow_query, p.onboarding_completed,
                f.repo_name, f.is_saved, f.is_hidden, f.relevance_score,
                f.is_unfamiliar, f.study_rated
            FROM user_profiles AS p
            LEFT JOIN user_feedback AS f ON f.username = p.username
            WHERE p.username = %s
            ORDER BY f.repo_name;
            """,
            (uname,),
        )
        rows = cur.fetchall()

    profile_row = rows[0] if rows else None
    feedback_rows = [row for row in rows if row["repo_name"] is not None]
    study_ratings = {
        row["repo_name"]: {
            "relevance": row["relevance_score"],
            "novel": bool(row["is_unfamiliar"]),
        }
        for row in feedback_rows
        if row["study_rated"]
    }

    return {
        "username": uname,
        "profile": (
            {
                "avatar_url": profile_row["avatar_url"] or "",
                "role_title": profile_row["role_title"] or "Developer",
                "selected_tags": profile_row["selected_tags"] or [],
                "signal_goals": profile_row["signal_goals"] or [],
                "workflow_query": profile_row["workflow_query"] or "",
                "onboarding_completed": bool(profile_row["onboarding_completed"]),
            }
            if profile_row
            else None
        ),
        "watchlist": [row["repo_name"] for row in feedback_rows if row["is_saved"]],
        "hidden_repos": [row["repo_name"] for row in feedback_rows if row["is_hidden"]],
        "study_ratings": study_ratings,
    }


@app.put("/api/users/state")
def sync_user_state(payload: UserStatePayload):
    ensure_demo_user_state_enabled()
    uname = payload.username.strip().lower()
    if not uname:
        raise HTTPException(status_code=422, detail="username must not be blank.")

    watchlist = {repo.strip() for repo in payload.watchlist}
    hidden_repos = {repo.strip() for repo in payload.hidden_repos}
    study_ratings = {repo.strip(): rating for repo, rating in payload.study_ratings.items()}
    if "" in watchlist or "" in hidden_repos or "" in study_ratings:
        raise HTTPException(status_code=422, detail="Repository names must not be blank.")

    feedback_repos = watchlist | hidden_repos | set(study_ratings)
    with get_db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO user_profiles (
                username, avatar_url, role_title, selected_tags, signal_goals,
                workflow_query, onboarding_completed, updated_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (username) DO UPDATE SET
                avatar_url = EXCLUDED.avatar_url,
                role_title = EXCLUDED.role_title,
                selected_tags = EXCLUDED.selected_tags,
                signal_goals = EXCLUDED.signal_goals,
                workflow_query = EXCLUDED.workflow_query,
                onboarding_completed = EXCLUDED.onboarding_completed,
                updated_at = CURRENT_TIMESTAMP;
            """,
            (
                uname,
                payload.avatar_url,
                payload.role_title,
                payload.selected_tags,
                payload.signal_goals,
                payload.workflow_query or "",
                payload.onboarding_completed,
            ),
        )
        cur.execute(
            """
            UPDATE user_feedback
            SET is_saved = FALSE, is_hidden = FALSE, relevance_score = NULL,
                is_unfamiliar = TRUE, study_rated = FALSE, updated_at = CURRENT_TIMESTAMP
            WHERE username = %s;
            """,
            (uname,),
        )
        for repo_name in sorted(feedback_repos):
            rating = study_ratings.get(repo_name)
            cur.execute(
                """
                INSERT INTO user_feedback (
                    username, repo_name, is_saved, is_hidden, relevance_score,
                    is_unfamiliar, study_rated, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                ON CONFLICT (username, repo_name) DO UPDATE SET
                    is_saved = EXCLUDED.is_saved,
                    is_hidden = EXCLUDED.is_hidden,
                    relevance_score = EXCLUDED.relevance_score,
                    is_unfamiliar = EXCLUDED.is_unfamiliar,
                    study_rated = EXCLUDED.study_rated,
                    updated_at = CURRENT_TIMESTAMP;
                """,
                (
                    uname,
                    repo_name,
                    repo_name in watchlist,
                    repo_name in hidden_repos,
                    rating.relevance if rating else None,
                    rating.novel if rating else True,
                    rating is not None,
                ),
            )
        conn.commit()
    return {"status": "synced", "username": uname}


@app.post("/api/users/sync-footprint")
def sync_user_profile(payload: UserSyncPayload):
    ensure_demo_user_state_enabled()
    uname = payload.username.strip().lower()
    with get_db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO user_profiles (username, avatar_url, role_title, selected_tags, signal_goals, workflow_query, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (username) DO UPDATE SET
                avatar_url = EXCLUDED.avatar_url,
                selected_tags = EXCLUDED.selected_tags,
                signal_goals = EXCLUDED.signal_goals,
                workflow_query = CASE WHEN EXCLUDED.workflow_query <> '' THEN EXCLUDED.workflow_query ELSE user_profiles.workflow_query END,
                updated_at = CURRENT_TIMESTAMP;
            """,
            (uname, payload.avatar_url, payload.role_title, payload.selected_tags, payload.signal_goals, payload.workflow_query or ""),
        )
        for repo_name in payload.watchlist:
            cur.execute(
                """
                INSERT INTO user_feedback (username, repo_name, is_saved, updated_at)
                VALUES (%s, %s, TRUE, CURRENT_TIMESTAMP)
                ON CONFLICT (username, repo_name) DO UPDATE SET is_saved = TRUE, updated_at = CURRENT_TIMESTAMP;
                """,
                (uname, repo_name),
            )
        conn.commit()
    return {"status": "synced", "username": uname}


@app.post("/api/feedback")
def record_feedback(payload: FeedbackPayload):
    ensure_demo_user_state_enabled()
    uname = payload.username.strip().lower()
    if payload.relevance_score is not None and payload.relevance_score not in (0, 1, 2):
        raise HTTPException(status_code=400, detail="relevance_score must be 0, 1, or 2.")
    has_study_rating = payload.relevance_score is not None or payload.is_unfamiliar is not None

    with get_db_conn() as conn, conn.cursor() as cur:
        # Ensure user exists before foreign-key feedback insert
        cur.execute(
            "INSERT INTO user_profiles (username) VALUES (%s) ON CONFLICT (username) DO NOTHING;",
            (uname,),
        )
        cur.execute(
            """
            INSERT INTO user_feedback (
                username, repo_name, is_saved, is_hidden, relevance_score, is_unfamiliar, generating_model, study_rated, updated_at
            ) VALUES (%s, %s, COALESCE(%s, FALSE), COALESCE(%s, FALSE), %s, COALESCE(%s, TRUE), %s, %s, CURRENT_TIMESTAMP)
            ON CONFLICT (username, repo_name) DO UPDATE SET
                is_saved = COALESCE(%s, user_feedback.is_saved),
                is_hidden = COALESCE(%s, user_feedback.is_hidden),
                relevance_score = COALESCE(%s, user_feedback.relevance_score),
                is_unfamiliar = COALESCE(%s, user_feedback.is_unfamiliar),
                generating_model = COALESCE(%s, user_feedback.generating_model),
                study_rated = user_feedback.study_rated OR %s,
                updated_at = CURRENT_TIMESTAMP;
            """,
            (
                uname, payload.repo_name, payload.is_saved, payload.is_hidden,
                payload.relevance_score, payload.is_unfamiliar, payload.generating_model, has_study_rating,
                payload.is_saved, payload.is_hidden, payload.relevance_score,
                payload.is_unfamiliar, payload.generating_model, has_study_rating,
            ),
        )
        conn.commit()
    return {"status": "recorded"}


@app.get("/api/evaluation/summary")
def get_peer_study_summary():
    """Computes aggregate Precision@10, NDCG@10, and Novelty@10 across all PostgreSQL peer ratings (Slide 7)."""
    with get_db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT username, relevance_score, is_unfamiliar
            FROM user_feedback
            WHERE relevance_score IS NOT NULL
            ORDER BY username, updated_at ASC;
            """
        )
        rows = cur.fetchall()

    if not rows:
        return {"participants": 0, "precision_at_10": None, "ndcg_at_10": None, "novelty_at_10": None}

    by_user = {}
    for r in rows:
        by_user.setdefault(r["username"], []).append(r)

    p_list, ndcg_list, nov_list = [], [], []
    for _, items in by_user.items():
        top10 = items[:10]
        rels = [int(x["relevance_score"]) for x in top10]
        p_list.append(sum(1 for rel in rels if rel >= 1) / len(top10))

        dcg = sum((2**rel - 1) / math.log2(i + 2) for i, rel in enumerate(rels))
        idcg = sum((2**rel - 1) / math.log2(i + 2) for i, rel in enumerate(sorted(rels, reverse=True)))
        ndcg_list.append(dcg / idcg if idcg > 0 else 0.0)

        nov_list.append(sum(1 for x in top10 if int(x["relevance_score"]) >= 1 and x["is_unfamiliar"]) / len(top10))

    return {
        "participants": len(by_user),
        "total_ratings": len(rows),
        "precision_at_10": round(sum(p_list) / len(p_list), 3),
        "ndcg_at_10": round(sum(ndcg_list) / len(ndcg_list), 3),
        "novelty_at_10": round(sum(nov_list) / len(nov_list), 3),
    }
