"""Rank catalog repositories from a text query.

TF-IDF is the lexical baseline. The semantic index uses a sentence transformer
when no encoder is injected. Repository text is the full name, description,
topics, and primary language, lowercased by the vectorizer. Tokens are
alphanumeric words of at least two characters. No stop-word list is applied.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.preprocessing import normalize


MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
_MODEL = None


@dataclass(frozen=True)
class Hit:
    repo_id: int
    full_name: str
    score: float
    matched_terms: tuple[str, ...]


@dataclass(frozen=True)
class TfidfIndex:
    vectorizer: TfidfVectorizer
    matrix: object
    repo_ids: tuple[int, ...]
    full_names: tuple[str, ...]
    archived: tuple[bool, ...]


@dataclass(frozen=True)
class SemanticIndex:
    vectors: np.ndarray
    repo_ids: tuple[int, ...]
    full_names: tuple[str, ...]
    archived: tuple[bool, ...]
    model_name: str


def repository_document(row: dict) -> str:
    """Build the text both indexes store for one repository."""
    topics = row.get("topics") or []
    if isinstance(topics, str):
        topics = [topics]
    parts = [
        str(row.get("full_name") or ""),
        str(row.get("description") or ""),
        " ".join(str(topic) for topic in topics),
        str(row.get("language") or ""),
    ]
    return "\n".join(part for part in parts if part)


def fit_tfidf(rows: list[dict]) -> TfidfIndex:
    documents = [repository_document(row) for row in rows]
    vectorizer = TfidfVectorizer(lowercase=True, token_pattern=r"(?u)\b[a-zA-Z0-9_]+\b")
    if any(documents):
        matrix = vectorizer.fit_transform(documents)
    else:
        matrix = vectorizer.fit_transform(["empty"])[:0]
    return TfidfIndex(
        vectorizer=vectorizer,
        matrix=matrix,
        repo_ids=tuple(int(row["repo_id"]) for row in rows),
        full_names=tuple(str(row.get("full_name") or "") for row in rows),
        archived=tuple(bool(row.get("archived")) for row in rows),
    )


def query_tfidf(
    index: TfidfIndex,
    text: str,
    limit: int = 10,
    exclude_archived: bool = True,
    hidden_repo_ids: set[int] | None = None,
) -> list[Hit]:
    if index.matrix.shape[0] == 0 or limit <= 0:
        return []
    query = index.vectorizer.transform([text])
    scores = (index.matrix @ query.T).toarray().ravel()
    query_terms = _present_terms(index.vectorizer, query)
    names = index.vectorizer.get_feature_names_out()

    def matched(position: int) -> tuple[str, ...]:
        row = index.matrix.getrow(int(position))
        terms = {names[column] for column in row.indices}
        return tuple(sorted(query_terms & terms))

    return _rank(
        index,
        scores,
        matched,
        limit=limit,
        exclude_archived=exclude_archived,
        hidden_repo_ids=hidden_repo_ids,
    )


def fit_semantic(rows: list[dict], encode, model_name: str = MODEL_NAME) -> SemanticIndex:
    documents = [repository_document(row) or " " for row in rows]
    vectors = np.asarray(encode(documents), dtype=np.float32)
    if vectors.ndim == 1:
        vectors = vectors.reshape(1, -1)
    if len(rows) == 0:
        vectors = np.zeros((0, 1), dtype=np.float32)
    vectors = normalize(vectors)
    return SemanticIndex(
        vectors=vectors,
        repo_ids=tuple(int(row["repo_id"]) for row in rows),
        full_names=tuple(str(row.get("full_name") or "") for row in rows),
        archived=tuple(bool(row.get("archived")) for row in rows),
        model_name=model_name,
    )


def query_semantic(
    index: SemanticIndex,
    text: str,
    encode,
    limit: int = 10,
    exclude_archived: bool = True,
    hidden_repo_ids: set[int] | None = None,
) -> list[Hit]:
    if index.vectors.shape[0] == 0 or limit <= 0:
        return []
    query = normalize(np.asarray(encode([text]), dtype=np.float32))
    scores = (index.vectors @ query.reshape(-1)).ravel()
    return _rank(
        index,
        scores,
        lambda _position: (),
        limit=limit,
        exclude_archived=exclude_archived,
        hidden_repo_ids=hidden_repo_ids,
    )


def encode_sentences(texts: list[str]):
    """Encode with the recorded MiniLM model, loading it once per process."""
    global _MODEL
    if _MODEL is None:
        from sentence_transformers import SentenceTransformer

        _MODEL = SentenceTransformer(MODEL_NAME)
    return _MODEL.encode(list(texts), normalize_embeddings=True)


def load_catalog_rows(lake_root: Path | str) -> tuple[str, list[dict]]:
    lake = Path(lake_root)
    snapshot_id = (lake / "gold" / "catalog" / "CURRENT").read_text(encoding="utf-8").strip()
    path = lake / "gold" / "catalog" / f"snapshot_id={snapshot_id}" / "repositories"
    table = pq.read_table(path)
    rows = table.to_pylist()
    return snapshot_id, rows


def write_indexes(lake_root: Path | str, encode=None) -> dict[str, str]:
    """Write both indexes beside the current gold snapshot."""
    import joblib

    snapshot_id, rows = load_catalog_rows(lake_root)
    directory = Path(lake_root) / "gold" / "catalog" / f"snapshot_id={snapshot_id}"
    tfidf_path = directory / "tfidf.joblib"
    semantic_path = directory / "semantic.npz"
    joblib.dump(fit_tfidf(rows), tfidf_path)
    encoder = encode if encode is not None else encode_sentences
    semantic = fit_semantic(rows, encoder)
    np.savez(
        semantic_path,
        vectors=semantic.vectors,
        repo_ids=np.asarray(semantic.repo_ids),
        full_names=np.asarray(semantic.full_names),
        archived=np.asarray(semantic.archived),
    )
    (directory / "semantic.json").write_text(
        json.dumps({"model_name": semantic.model_name}, indent=2) + "\n",
        encoding="utf-8",
    )
    return {"snapshot_id": snapshot_id, "tfidf": str(tfidf_path), "semantic": str(semantic_path)}


def _present_terms(vectorizer: TfidfVectorizer, query) -> set[str]:
    names = vectorizer.get_feature_names_out()
    indices = query.nonzero()[1]
    return {names[index] for index in indices}


def _rank(index, scores, matched, limit: int, exclude_archived: bool, hidden_repo_ids: set[int] | None):
    hidden = hidden_repo_ids or set()
    order = np.argsort(-scores)
    hits = []
    for position in order:
        if scores[position] <= 0:
            break
        if exclude_archived and index.archived[position]:
            continue
        repo_id = int(index.repo_ids[position])
        if repo_id in hidden:
            continue
        hits.append(
            Hit(repo_id, index.full_names[position], float(scores[position]), matched(int(position)))
        )
        if len(hits) >= limit:
            break
    return hits
