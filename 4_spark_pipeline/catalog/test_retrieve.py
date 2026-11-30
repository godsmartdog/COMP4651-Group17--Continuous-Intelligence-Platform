"""Retrieval tests use the public rank functions and fixture documents."""

import unittest

import numpy as np

from catalog.retrieve import fit_semantic, fit_tfidf, query_semantic, query_tfidf


def _row(repo_id, name, description, language="", topics=(), archived=False):
    return {
        "repo_id": repo_id,
        "full_name": name,
        "description": description,
        "language": language,
        "topics": list(topics),
        "archived": archived,
    }


class Retrieve(unittest.TestCase):
    def test_tfidf_ranks_lexical_overlap_and_skips_hidden_and_archived(self):
        index = fit_tfidf(
            [
                _row(1, "acme/web", "Python web framework for APIs", "Python", ["http"]),
                _row(2, "acme/compiler", "Rust compiler backend", "Rust", ["llvm"]),
                _row(3, "acme/old-web", "Python web toolkit", "Python", archived=True),
            ]
        )
        hits = query_tfidf(index, "python web framework", limit=10, hidden_repo_ids={1})
        self.assertEqual([hit.repo_id for hit in hits], [])
        hits = query_tfidf(index, "python web framework", limit=10)
        self.assertEqual(hits[0].repo_id, 1)
        self.assertIn("python", hits[0].matched_terms)
        self.assertNotIn(3, [hit.repo_id for hit in hits])
        self.assertGreater(hits[0].score, 0)

    def test_semantic_query_uses_the_injected_encoder(self):
        rows = [
            _row(1, "acme/web", "Python web framework"),
            _row(2, "acme/compiler", "Rust compiler backend"),
        ]

        def encode(texts):
            vectors = []
            for text in texts:
                lowered = text.lower()
                vectors.append(
                    [
                        float(lowered.count("python") + lowered.count("web")),
                        float(lowered.count("rust") + lowered.count("compiler")),
                    ]
                )
            return np.asarray(vectors, dtype=np.float32)

        index = fit_semantic(rows, encode, model_name="test-encoder")
        hits = query_semantic(index, "python web compiler", encode, limit=2)
        self.assertEqual(hits[0].repo_id, 1)
        self.assertEqual(hits[0].full_name, "acme/web")
        self.assertGreater(hits[0].score, hits[1].score)

    def test_encode_sentences_loads_the_model_once(self):
        import sentence_transformers

        import catalog.retrieve as retrieve

        calls = []

        class FakeModel:
            def __init__(self, name):
                calls.append(name)

            def encode(self, texts, normalize_embeddings=False):
                return np.ones((len(list(texts)), 2), dtype=np.float32)

        original = sentence_transformers.SentenceTransformer
        sentence_transformers.SentenceTransformer = FakeModel
        retrieve._MODEL = None
        try:
            retrieve.encode_sentences(["python web"])
            retrieve.encode_sentences(["rust compiler"])
        finally:
            sentence_transformers.SentenceTransformer = original
            retrieve._MODEL = None
        self.assertEqual(calls, [retrieve.MODEL_NAME])


if __name__ == "__main__":
    unittest.main()
