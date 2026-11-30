import json
import pickle
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from ml_models.build_retrieval_indexes import (
    build_repository_documents,
    build_snapshot_indexes,
    validate_artifacts,
)


class RetrievalIndexValidationTests(unittest.TestCase):
    def setUp(self):
        self.repos = [
            {
                "repo_name": "owner/project",
                "description": "A test repository",
                "language": "Python",
                "topics": ["search"],
                "semantic_concepts": ["retrieval"],
            },
            {
                "repo_name": "owner/other",
                "description": None,
                "language": "Rust",
                "topics": [],
                "semantic_concepts": [],
            },
        ]
        self.repo_names = [repo["repo_name"] for repo in self.repos]
        self.embeddings = np.ones((2, 3), dtype=np.float32)
        self.tfidf_artifact = {
            "snapshot_id": "test-snapshot",
            "repo_names": self.repo_names,
            "matrix": type("Matrix", (), {"shape": (2, 4)})(),
        }
        self.manifest = {
            "snapshot_id": "test-snapshot",
            "repo_names": self.repo_names,
            "embedding_shape": [2, 3],
            "tfidf_shape": [2, 4],
            "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
        }

    def test_builds_stable_lexical_and_semantic_documents(self):
        lexical_docs, semantic_docs = build_repository_documents(self.repos)

        self.assertEqual(
            lexical_docs,
            [
                "owner/project A test repository search Python",
                "owner/other Rust",
            ],
        )
        self.assertEqual(
            semantic_docs,
            [
                "owner/project A test repository search Python retrieval",
                "owner/other Rust",
            ],
        )

    def test_rejects_artifacts_with_mismatched_repository_order(self):
        self.tfidf_artifact["repo_names"] = list(reversed(self.repo_names))

        with self.assertRaisesRegex(ValueError, "repository order"):
            validate_artifacts(
                "test-snapshot",
                self.repo_names,
                self.tfidf_artifact,
                self.embeddings,
                self.manifest,
            )

    def test_rejects_embeddings_with_wrong_repository_count(self):
        embeddings = np.ones((1, 3), dtype=np.float32)
        self.manifest["embedding_shape"] = [1, 3]

        with self.assertRaisesRegex(ValueError, "rows"):
            validate_artifacts(
                "test-snapshot",
                self.repo_names,
                self.tfidf_artifact,
                embeddings,
                self.manifest,
            )

    def test_writes_validated_snapshot_artifacts(self):
        class FakeModel:
            def encode(self, documents, **kwargs):
                return np.ones((len(documents), 3), dtype=np.float32)

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch(
                "ml_models.build_retrieval_indexes.DATA_LAKEHOUSE_DIR",
                Path(temp_dir),
            ):
                tfidf_path, embedding_path, manifest = build_snapshot_indexes(
                    "test-snapshot",
                    self.repos,
                    FakeModel(),
                )

            artifact_dir = Path(temp_dir) / Path(tfidf_path).parent
            with (Path(temp_dir) / tfidf_path).open("rb") as file:
                tfidf_artifact = pickle.load(file)
            embeddings = np.load(Path(temp_dir) / embedding_path, allow_pickle=False)
            saved_manifest = json.loads(
                (artifact_dir / "manifest.json").read_text(encoding="utf-8")
            )

        self.assertEqual(tfidf_artifact["repo_names"], self.repo_names)
        self.assertEqual(embeddings.shape, (2, 3))
        self.assertEqual(saved_manifest, manifest)


if __name__ == "__main__":
    unittest.main()
