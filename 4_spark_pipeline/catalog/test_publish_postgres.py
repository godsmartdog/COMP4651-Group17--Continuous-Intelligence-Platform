import unittest
from unittest.mock import patch

import catalog.publish_postgres as publisher


def _gold_row(repo_id, name, score, **overrides):
    row = {
        "repo_id": repo_id,
        "full_name": name,
        "description": "A repository",
        "language": "Python",
        "topics": ["data"],
        "semantic_concepts": ["analytics"],
        "repo_created_at": "2024-01-01T00:00:00Z",
        "is_newly_created": False,
        "window_24h_watch_count": 8,
        "window_24h_fork_count": 2,
        "window_24h_issues_count": 1,
        "window_24h_pull_request_count": 3,
        "window_24h_push_count": 4,
        "baseline_avg_7d": 1.5,
        "momentum_z_score": score,
        "ml_cluster": "High Momentum",
        "hourly_history": [0, 2],
    }
    row.update(overrides)
    return row


class ServingRowsTests(unittest.TestCase):
    def test_maps_api_fields_and_assigns_stable_rank_order(self):
        rows = publisher.serving_rows([
            _gold_row(2, "zeta/project", 1.0, topics=["python-tools"]),
            _gold_row(1, "alpha/project", 1.0, topics=["data-pipeline"]),
            _gold_row(3, "new/project", 2.0, is_newly_created=True),
        ])

        self.assertEqual(
            [row["repo_name"] for row in rows],
            ["new/project", "alpha/project", "zeta/project"],
        )
        self.assertEqual([row["rank_order"] for row in rows], [1, 2, 3])
        self.assertEqual(rows[1]["stars_24h"], 8)
        self.assertEqual(rows[1]["pushes_24h"], 4)
        self.assertEqual(rows[1]["semantic_concepts"], ["data-pipeline"])
        self.assertIn("data-spark", rows[1]["tags"])
        self.assertTrue(rows[0]["is_newly_created"])

    def test_rejects_empty_or_duplicate_gold_rows(self):
        with self.assertRaisesRegex(ValueError, "empty"):
            publisher.serving_rows([])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            publisher.serving_rows([
                _gold_row(1, "same/repo", 1.0),
                _gold_row(2, "same/repo", 0.0),
            ])


class _FakeCursor:
    def __init__(self, repository_count):
        self.repository_count = repository_count
        self.queries = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, params=None):
        self.queries.append(" ".join(query.split()))
        self.rowcount = 1

    def fetchone(self):
        return {"repo_count": self.repository_count}


class _FakeConnection:
    def __init__(self, repository_count):
        self.fake_cursor = _FakeCursor(repository_count)
        self.exit_exception = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.exit_exception = exc_type
        return False

    def cursor(self):
        return self.fake_cursor


class PublishSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.repositories = publisher.serving_rows([
            _gold_row(1, "acme/project", 1.0),
        ])

    def test_activates_candidate_only_after_candidate_rows_are_written(self):
        connection = _FakeConnection(len(self.repositories))
        with (
            patch.object(publisher, "get_db_conn", return_value=connection),
            patch.object(publisher, "execute_values") as execute_values,
        ):
            publisher.publish_snapshot(
                "snapshot-1",
                self.repositories,
                events_processed=10,
                tfidf_index_path="indexes/snapshot-1/tfidf.pkl",
                embed_index_path="indexes/snapshot-1/embeddings.npy",
            )

        queries = connection.fake_cursor.queries
        activation = next(i for i, query in enumerate(queries) if "SET is_active = TRUE" in query)
        self.assertEqual(queries[0], "SELECT pg_advisory_xact_lock(%s, %s);")
        self.assertTrue(any("SET is_active = FALSE" in query for query in queries[:activation]))
        self.assertTrue(any("DELETE FROM repositories_gold" in query for query in queries[:activation]))
        execute_values.assert_called_once()
        self.assertIsNone(connection.exit_exception)

    def test_database_failure_escapes_transaction_without_activation(self):
        connection = _FakeConnection(len(self.repositories))
        with (
            patch.object(publisher, "get_db_conn", return_value=connection),
            patch.object(
                publisher,
                "execute_values",
                side_effect=RuntimeError("insert failed"),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "insert failed"):
                publisher.publish_snapshot(
                    "snapshot-1",
                    self.repositories,
                    events_processed=10,
                    tfidf_index_path="indexes/snapshot-1/tfidf.pkl",
                    embed_index_path="indexes/snapshot-1/embeddings.npy",
                )

        self.assertIs(connection.exit_exception, RuntimeError)
        self.assertFalse(any(
            "SET is_active = TRUE" in query
            for query in connection.fake_cursor.queries
        ))


if __name__ == "__main__":
    unittest.main()
