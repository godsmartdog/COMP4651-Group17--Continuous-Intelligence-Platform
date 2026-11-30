import hashlib
import json
import os
import pickle
import re
import tempfile
import uuid
from pathlib import Path

import numpy as np
import psycopg2
from psycopg2.extras import RealDictCursor
from sentence_transformers import SentenceTransformer
from sklearn.feature_extraction.text import TfidfVectorizer


MODEL_NAME = os.getenv("EMBEDDING_MODEL_NAME", "sentence-transformers/all-MiniLM-L6-v2")
DEFAULT_LAKEHOUSE_DIR = Path(__file__).resolve().parents[2] / "data_lakehouse"
DATA_LAKEHOUSE_DIR = Path(os.getenv("DATA_LAKEHOUSE_DIR", DEFAULT_LAKEHOUSE_DIR)).resolve()
MODEL_DIR = Path(os.getenv(
    "EMBEDDING_MODEL_PATH",
    DATA_LAKEHOUSE_DIR / "models" / "all-MiniLM-L6-v2",
)).resolve()
MODEL_INFO_PATH = MODEL_DIR / "model-info.json"


def get_db_conn():
    database_url = os.getenv("DATABASE_URL", "").strip()
    if database_url:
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


def build_repository_documents(repos):
    lexical_docs = []
    semantic_docs = []
    for repo in repos:
        lexical = " ".join(part for part in (
            repo["repo_name"],
            repo.get("description") or "",
            " ".join(repo.get("topics") or []),
            repo.get("language") or "",
        ) if part)
        lexical_docs.append(lexical)
        semantic_docs.append(" ".join((
            lexical,
            " ".join(repo.get("semantic_concepts") or []),
        )).strip())
    return lexical_docs, semantic_docs


def get_active_catalog(conn):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT snapshot_id FROM catalog_snapshots WHERE is_active = TRUE LIMIT 1;"
        )
        snapshot = cur.fetchone()
        if not snapshot:
            raise RuntimeError("Cannot build retrieval indexes: no active catalog snapshot.")

        cur.execute(
            """
            SELECT repo_name, description, language, topics, semantic_concepts
            FROM repositories_gold
            WHERE snapshot_id = %s
            ORDER BY momentum_z_score DESC, repo_name ASC;
            """,
            (snapshot["snapshot_id"],),
        )
        repos = cur.fetchall()

    if not repos:
        raise RuntimeError(
            f"Cannot build retrieval indexes: snapshot {snapshot['snapshot_id']} has no repositories."
        )
    return snapshot["snapshot_id"], repos


def load_and_persist_embedding_model():
    if MODEL_DIR.is_dir():
        if not MODEL_INFO_PATH.is_file():
            raise RuntimeError(f"Embedding model metadata is missing: {MODEL_INFO_PATH}")
        model_info = json.loads(MODEL_INFO_PATH.read_text(encoding="utf-8"))
        if model_info.get("model_name") != MODEL_NAME:
            raise ValueError(
                f"Stored embedding model {model_info.get('model_name')!r} "
                f"does not match configured model {MODEL_NAME!r}."
            )
        return SentenceTransformer(str(MODEL_DIR))

    model = SentenceTransformer(MODEL_NAME)
    MODEL_DIR.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".model-", dir=MODEL_DIR.parent) as temp_dir:
        temp_model_dir = Path(temp_dir) / "model"
        model.save(str(temp_model_dir))
        (temp_model_dir / "model-info.json").write_text(
            json.dumps({"model_name": MODEL_NAME}, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_model_dir, MODEL_DIR)
    return model


def validate_artifacts(snapshot_id, repo_names, tfidf_artifact, embeddings, manifest):
    expected_names = list(repo_names)
    if tfidf_artifact.get("snapshot_id") != snapshot_id:
        raise ValueError("TF-IDF artifact snapshot_id does not match the active snapshot.")
    if tfidf_artifact.get("repo_names") != expected_names:
        raise ValueError("TF-IDF artifact repository order does not match its manifest.")
    if tfidf_artifact["matrix"].shape[0] != len(expected_names):
        raise ValueError("TF-IDF matrix row count does not match repository count.")
    if embeddings.ndim != 2 or embeddings.shape[0] != len(expected_names):
        raise ValueError("Embedding matrix rows do not match repository count.")
    if embeddings.shape[1] == 0 or not np.isfinite(embeddings).all():
        raise ValueError("Embedding matrix must have a non-empty, finite feature dimension.")
    if manifest.get("snapshot_id") != snapshot_id:
        raise ValueError("Index manifest snapshot_id does not match the active snapshot.")
    if manifest.get("repo_names") != expected_names:
        raise ValueError("Index manifest repository order does not match the active snapshot.")
    if manifest.get("embedding_shape") != list(embeddings.shape):
        raise ValueError("Index manifest embedding shape does not match the artifact.")
    if manifest.get("tfidf_shape") != list(tfidf_artifact["matrix"].shape):
        raise ValueError("Index manifest TF-IDF shape does not match the artifact.")
    if manifest.get("embedding_model") != MODEL_NAME:
        raise ValueError("Index manifest embedding model does not match the configured model.")


def build_snapshot_indexes(snapshot_id, repos, model):
    if not re.fullmatch(r"[A-Za-z0-9._-]+", snapshot_id):
        raise ValueError(f"Unsafe snapshot_id for artifact path: {snapshot_id!r}")

    repo_names = [repo["repo_name"] for repo in repos]
    lexical_docs, semantic_docs = build_repository_documents(repos)
    vectorizer = TfidfVectorizer(sublinear_tf=True, stop_words="english")
    try:
        matrix = vectorizer.fit_transform(lexical_docs)
    except ValueError as exc:
        raise ValueError("Cannot create TF-IDF index from the active repository documents.") from exc

    embeddings = np.asarray(
        model.encode(
            semantic_docs,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        ),
        dtype=np.float32,
    )
    if embeddings.ndim != 2 or embeddings.shape[0] != len(repo_names):
        raise ValueError("Sentence Transformer returned an embedding matrix with invalid dimensions.")

    repo_names_hash = hashlib.sha256(
        json.dumps(repo_names, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    manifest = {
        "snapshot_id": snapshot_id,
        "repo_names": repo_names,
        "repo_names_sha256": repo_names_hash,
        "embedding_model": MODEL_NAME,
        "embedding_shape": list(embeddings.shape),
        "tfidf_shape": list(matrix.shape),
    }
    tfidf_artifact = {
        "snapshot_id": snapshot_id,
        "repo_names": repo_names,
        "vectorizer": vectorizer,
        "matrix": matrix,
    }
    validate_artifacts(snapshot_id, repo_names, tfidf_artifact, embeddings, manifest)

    snapshot_dir = DATA_LAKEHOUSE_DIR / "indexes" / snapshot_id
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    build_id = uuid.uuid4().hex
    final_dir = snapshot_dir / build_id

    with tempfile.TemporaryDirectory(prefix=".index-build-", dir=snapshot_dir) as temp_dir:
        temp_path = Path(temp_dir)
        with (temp_path / "tfidf.pkl").open("wb") as file:
            pickle.dump(tfidf_artifact, file, protocol=pickle.HIGHEST_PROTOCOL)
        with (temp_path / "embeddings.npy").open("wb") as file:
            np.save(file, embeddings, allow_pickle=False)
        (temp_path / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n",
            encoding="utf-8",
        )
        with (temp_path / "tfidf.pkl").open("rb") as file:
            persisted_tfidf = pickle.load(file)
        persisted_embeddings = np.load(temp_path / "embeddings.npy", allow_pickle=False)
        persisted_manifest = json.loads(
            (temp_path / "manifest.json").read_text(encoding="utf-8")
        )
        validate_artifacts(
            snapshot_id,
            repo_names,
            persisted_tfidf,
            persisted_embeddings,
            persisted_manifest,
        )
        os.replace(temp_path, final_dir)

    tfidf_relative_path = (final_dir / "tfidf.pkl").relative_to(DATA_LAKEHOUSE_DIR).as_posix()
    embeddings_relative_path = (final_dir / "embeddings.npy").relative_to(DATA_LAKEHOUSE_DIR).as_posix()
    return tfidf_relative_path, embeddings_relative_path, manifest


def publish_snapshot_indexes(snapshot_id, tfidf_path, embeddings_path):
    with get_db_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            UPDATE catalog_snapshots
            SET tfidf_index_path = %s, embed_index_path = %s
            WHERE snapshot_id = %s AND is_active = TRUE;
            """,
            (tfidf_path, embeddings_path, snapshot_id),
        )
        if cur.rowcount != 1:
            raise RuntimeError(
                f"Snapshot {snapshot_id} stopped being active before index publication."
            )
        conn.commit()


def main():
    with get_db_conn() as conn:
        snapshot_id, repos = get_active_catalog(conn)

    model = load_and_persist_embedding_model()
    tfidf_path, embeddings_path, manifest = build_snapshot_indexes(snapshot_id, repos, model)
    publish_snapshot_indexes(snapshot_id, tfidf_path, embeddings_path)
    print(json.dumps({
        "snapshot_id": snapshot_id,
        "repository_count": len(repos),
        "tfidf_index_path": tfidf_path,
        "embed_index_path": embeddings_path,
        "embedding_shape": manifest["embedding_shape"],
    }, indent=2))


if __name__ == "__main__":
    main()
