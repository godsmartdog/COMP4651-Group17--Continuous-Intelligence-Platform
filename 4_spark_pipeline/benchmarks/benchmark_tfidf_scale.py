"""Benchmark TF-IDF scaling on deterministic synthetic repository documents.

The generated records exist only in memory and are not published to PostgreSQL.
This measures indexing and query cost, not recommendation relevance.
"""

from __future__ import annotations

import json
import random
import statistics
import tempfile
import time
from pathlib import Path

import joblib
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from ml_models.build_retrieval_indexes import build_repository_documents


CASES = ((1_000, 2_500), (10_000, 10_000), (50_000, 25_000))
TERMS_PER_REPOSITORY = 24
BUILD_REPEATS = 3
QUERIES_PER_CASE = 5
QUERY_REPEATS = 100


def synthetic_repositories(repository_count: int, vocabulary_size: int) -> list[dict]:
    rng = random.Random(repository_count + vocabulary_size)
    vocabulary = [f"topic{index:05d}" for index in range(vocabulary_size)]
    owner_count = max(10, repository_count // 20)
    repositories = []

    for index in range(repository_count):
        topics = rng.sample(vocabulary, k=TERMS_PER_REPOSITORY)
        repositories.append({
            "repo_name": f"org{index % owner_count:05d}/repo{index:06d}",
            "description": f"Open source developer project about {' '.join(topics)}",
            "language": ("Python", "TypeScript", "Rust", "Go", "Java")[index % 5],
            "topics": topics[:4],
            "semantic_concepts": [],
        })

    return repositories


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    return ordered[round((len(ordered) - 1) * fraction)]


def benchmark_case(repository_count: int, vocabulary_size: int) -> dict:
    repositories = synthetic_repositories(repository_count, vocabulary_size)
    lexical_documents, _semantic_documents = build_repository_documents(repositories)
    vectorizer_args = {"sublinear_tf": True, "stop_words": "english"}

    warmup = TfidfVectorizer(**vectorizer_args)
    warmup.fit_transform(lexical_documents[: min(100, len(lexical_documents))])

    build_times = []
    vectorizer = None
    matrix = None
    for _ in range(BUILD_REPEATS):
        vectorizer = TfidfVectorizer(**vectorizer_args)
        started = time.perf_counter()
        matrix = vectorizer.fit_transform(lexical_documents)
        build_times.append(time.perf_counter() - started)

    if vectorizer is None or matrix is None:
        raise RuntimeError("TF-IDF index construction did not produce an index.")
    queries = [
        " ".join(f"topic{index:05d}" for index in range(start, start + 3))
        for start in range(0, QUERIES_PER_CASE * 3, 3)
    ]

    for query in queries:
        query_vector = vectorizer.transform([query])
        scores = cosine_similarity(query_vector, matrix).ravel()
        np.argsort(-scores)[:10]

    query_times = []
    zero_score_runs = 0
    for _ in range(QUERY_REPEATS):
        for query in queries:
            started = time.perf_counter()
            query_vector = vectorizer.transform([query])
            scores = cosine_similarity(query_vector, matrix).ravel()
            np.argsort(-scores)[:10]
            query_times.append(time.perf_counter() - started)
            zero_score_runs += int(not np.any(scores > 0))

    with tempfile.TemporaryDirectory(prefix="gitpulse-tfidf-bench-") as directory:
        index_path = Path(directory) / "index.joblib"
        joblib.dump({"vectorizer": vectorizer, "matrix": matrix}, index_path)
        serialized_bytes = index_path.stat().st_size

    sparse_matrix_bytes = (
        matrix.data.nbytes + matrix.indices.nbytes + matrix.indptr.nbytes
    )
    return {
        "repositories": repository_count,
        "requested_shared_topic_vocabulary": vocabulary_size,
        "actual_tfidf_features": int(matrix.shape[1]),
        "matrix_nonzero_values": int(matrix.nnz),
        "sparse_matrix_bytes": sparse_matrix_bytes,
        "serialized_vectorizer_and_matrix_bytes": serialized_bytes,
        "index_build_repeats": BUILD_REPEATS,
        "index_build_median_ms": round(statistics.median(build_times) * 1000, 3),
        "queries": QUERIES_PER_CASE,
        "repeats_per_query": QUERY_REPEATS,
        "query_runs": len(query_times),
        "query_latency_p50_ms": round(percentile(query_times, 0.50) * 1000, 3),
        "query_latency_p95_ms": round(percentile(query_times, 0.95) * 1000, 3),
        "zero_score_runs": zero_score_runs,
    }


def main() -> None:
    print(json.dumps({
        "kind": "synthetic TF-IDF scaling benchmark",
        "not_for_quality_claims": True,
        "vectorizer": {"sublinear_tf": True, "stop_words": "english"},
        "query_timing_includes": "vectorization, cosine scoring, and top-10 selection",
        "cases": [
            benchmark_case(repository_count, vocabulary_size)
            for repository_count, vocabulary_size in CASES
        ],
    }, indent=2))


if __name__ == "__main__":
    main()
