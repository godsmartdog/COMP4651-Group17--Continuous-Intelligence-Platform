"""Compare TF-IDF and MiniLM retrieval costs on the same synthetic corpora."""

from __future__ import annotations

import json
import statistics
import tempfile
import time
from pathlib import Path

import joblib
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from benchmark_tfidf_scale import (
    BUILD_REPEATS,
    QUERIES_PER_CASE,
    build_repository_documents,
    percentile,
    synthetic_repositories,
)
from ml_models.build_retrieval_indexes import (
    MODEL_DIR,
    MODEL_NAME,
    load_and_persist_embedding_model,
)


EMBEDDING_BATCH_SIZE = 32
COMPARISON_CASES = ((100, 250), (200, 500), (500, 1_250))
COMPARISON_QUERY_REPEATS = 20
VECTORIZER_ARGS = {"sublinear_tf": True, "stop_words": "english"}


def _queries(query_count: int) -> list[str]:
    return [
        " ".join(f"topic{index:05d}" for index in range(start, start + 3))
        for start in range(0, query_count * 3, 3)
    ]


def _time_tfidf(lexical_documents: list[str], queries: list[str]) -> dict:
    warmup = TfidfVectorizer(**VECTORIZER_ARGS)
    warmup.fit_transform(lexical_documents[: min(100, len(lexical_documents))])

    build_times = []
    vectorizer = None
    matrix = None
    for _ in range(BUILD_REPEATS):
        vectorizer = TfidfVectorizer(**VECTORIZER_ARGS)
        started = time.perf_counter()
        matrix = vectorizer.fit_transform(lexical_documents)
        build_times.append(time.perf_counter() - started)

    if vectorizer is None or matrix is None:
        raise RuntimeError("TF-IDF index construction did not produce an index.")

    query_times = []
    zero_score_runs = 0
    for query in queries:
        query_vector = vectorizer.transform([query])
        scores = cosine_similarity(query_vector, matrix).ravel()
        np.argsort(-scores)[:10]

    for _ in range(COMPARISON_QUERY_REPEATS):
        for query in queries:
            started = time.perf_counter()
            query_vector = vectorizer.transform([query])
            scores = cosine_similarity(query_vector, matrix).ravel()
            np.argsort(-scores)[:10]
            query_times.append(time.perf_counter() - started)
            zero_score_runs += int(not np.any(scores > 0))

    with tempfile.TemporaryDirectory(prefix="gitpulse-tfidf-compare-") as directory:
        index_path = Path(directory) / "index.joblib"
        joblib.dump({"vectorizer": vectorizer, "matrix": matrix}, index_path)
        serialized_bytes = index_path.stat().st_size

    return {
        "features": int(matrix.shape[1]),
        "matrix_nonzero_values": int(matrix.nnz),
        "serialized_index_bytes": serialized_bytes,
        "build_median_ms": round(statistics.median(build_times) * 1000, 3),
        "query_p50_ms": round(percentile(query_times, 0.50) * 1000, 3),
        "query_p95_ms": round(percentile(query_times, 0.95) * 1000, 3),
        "zero_score_runs": zero_score_runs,
    }


def _time_minilm(model, semantic_documents: list[str], queries: list[str]) -> dict:
    model.encode(
        semantic_documents[: min(100, len(semantic_documents))],
        batch_size=EMBEDDING_BATCH_SIZE,
        convert_to_numpy=True,
        normalize_embeddings=True,
        show_progress_bar=False,
    )

    build_times = []
    embeddings = None
    for _ in range(BUILD_REPEATS):
        started = time.perf_counter()
        embeddings = np.asarray(
            model.encode(
                semantic_documents,
                batch_size=EMBEDDING_BATCH_SIZE,
                convert_to_numpy=True,
                normalize_embeddings=True,
                show_progress_bar=False,
            ),
            dtype=np.float32,
        )
        build_times.append(time.perf_counter() - started)

    if embeddings is None or embeddings.ndim != 2:
        raise RuntimeError("MiniLM did not produce a two-dimensional embedding matrix.")

    for query in queries:
        model.encode(
            [query],
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
    query_times = []
    for _ in range(COMPARISON_QUERY_REPEATS):
        for query in queries:
            started = time.perf_counter()
            query_vector = np.asarray(
                model.encode(
                    [query],
                    convert_to_numpy=True,
                    normalize_embeddings=True,
                    show_progress_bar=False,
                ),
                dtype=np.float32,
            )[0]
            scores = embeddings @ query_vector
            np.argsort(-scores)[:10]
            query_times.append(time.perf_counter() - started)

    with tempfile.TemporaryDirectory(prefix="gitpulse-minilm-compare-") as directory:
        index_path = Path(directory) / "embeddings.npy"
        np.save(index_path, embeddings, allow_pickle=False)
        serialized_bytes = index_path.stat().st_size

    return {
        "model": MODEL_NAME,
        "embedding_dimensions": int(embeddings.shape[1]),
        "serialized_index_bytes": serialized_bytes,
        "build_median_ms": round(statistics.median(build_times) * 1000, 3),
        "query_p50_ms": round(percentile(query_times, 0.50) * 1000, 3),
        "query_p95_ms": round(percentile(query_times, 0.95) * 1000, 3),
    }


def benchmark_case(model, repository_count: int, vocabulary_size: int) -> dict:
    repositories = synthetic_repositories(repository_count, vocabulary_size)
    lexical_documents, semantic_documents = build_repository_documents(repositories)
    queries = _queries(QUERIES_PER_CASE)
    return {
        "repositories": repository_count,
        "requested_shared_topic_vocabulary": vocabulary_size,
        "tfidf": _time_tfidf(lexical_documents, queries),
        "minilm": _time_minilm(model, semantic_documents, queries),
        "query_runs_per_method": len(queries) * COMPARISON_QUERY_REPEATS,
    }


def main() -> None:
    model_directory_preexisting = MODEL_DIR.is_dir()
    started = time.perf_counter()
    model = load_and_persist_embedding_model()
    model_load_ms = round((time.perf_counter() - started) * 1000, 3)

    print(json.dumps({
        "kind": "synthetic TF-IDF vs MiniLM runtime comparison",
        "corpus_kind": "Deterministic synthetic documents generated in memory.",
        "not_for_quality_claims": True,
        "model_load_ms": model_load_ms,
        "model_directory_preexisting": model_directory_preexisting,
        "model_path": str(MODEL_DIR),
        "device": str(model.device),
        "tfidf_vectorizer": VECTORIZER_ARGS,
        "minilm_embedding_batch_size": EMBEDDING_BATCH_SIZE,
        "scope_note": "This comparison uses 100, 200, and 500 repositories; the separate TF-IDF scale run covers 1k, 10k, and 50k.",
        "query_timing_includes": "Query vectorization or encoding, cosine scoring, and top-10 selection.",
        "index_build_repeats_per_method": BUILD_REPEATS,
        "queries_per_case": QUERIES_PER_CASE,
        "repeats_per_query": COMPARISON_QUERY_REPEATS,
        "cases": [
            benchmark_case(model, repository_count, vocabulary_size)
            for repository_count, vocabulary_size in COMPARISON_CASES
        ],
        "quality_metrics": "Not measured; synthetic documents do not provide relevance judgments.",
    }, indent=2))


if __name__ == "__main__":
    main()
