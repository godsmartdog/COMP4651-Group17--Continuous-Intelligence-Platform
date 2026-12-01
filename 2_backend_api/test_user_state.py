import unittest
from unittest.mock import patch

from pydantic import ValidationError

import app


class FakeCursor:
    def __init__(self, many_rows=None):
        self.statements = []
        self.many_rows = list(many_rows or [])

    def execute(self, query, params=None):
        self.statements.append((query, params))

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def fetchall(self):
        return self.many_rows.pop(0)

    def fetchone(self):
        return self.many_rows.pop(0)


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.committed = True


class UserStateApiTests(unittest.TestCase):
    def test_user_state_read_and_write_routes_are_registered(self):
        routes = {}
        for route in app.app.routes:
            if getattr(route, "methods", None):
                routes.setdefault(route.path, set()).update(route.methods)
        self.assertIn("GET", routes["/api/users/state"])
        self.assertIn("PUT", routes["/api/users/state"])

    def test_read_only_demo_disables_user_state_api(self):
        payload = app.UserStatePayload(username="demo")
        with patch("app._env_enabled", return_value=True):
            with self.assertRaises(app.HTTPException) as error:
                app.sync_user_state(payload)
        self.assertEqual(error.exception.status_code, 403)
        with patch("app._env_enabled", return_value=True):
            with self.assertRaises(app.HTTPException) as error:
                app.get_user_state("demo")
        self.assertEqual(error.exception.status_code, 403)

    def test_health_rejects_snapshot_count_mismatch(self):
        cursor = FakeCursor(many_rows=[{
            "snapshot_id": "render-demo-v1",
            "published_at": None,
            "repos_indexed": 142380,
            "actual_repos": 8,
        }])
        connection = FakeConnection(cursor)

        with patch("app.get_db_conn", return_value=connection):
            with self.assertRaises(app.HTTPException) as error:
                app.health_check()

        self.assertEqual(error.exception.status_code, 503)

    def test_event_distribution_uses_catalog_activity_counts(self):
        distribution = app.build_event_distribution([{
            "pushes_24h": 4,
            "stars_24h": 2,
            "prs_24h": 2,
            "issues_24h": 1,
            "forks_24h": 1,
        }])

        self.assertEqual(distribution["shares"], [40.0, 20.0, 20.0, 10.0, 10.0])

    def test_sync_replaces_profile_and_full_feedback_state(self):
        cursor = FakeCursor()
        connection = FakeConnection(cursor)
        payload = app.UserStatePayload(
            username=" Demo ",
            avatar_url="https://example.test/avatar.png",
            role_title="Engineer",
            selected_tags=["python"],
            signal_goals=["semantic"],
            workflow_query="RAG tooling",
            onboarding_completed=True,
            watchlist=["org/saved", "org/shared"],
            hidden_repos=["org/hidden", "org/shared"],
            study_ratings={
                "org/shared": {"relevance": 2, "novel": False},
                "org/rated": {"relevance": 0, "novel": True},
            },
        )

        with patch("app.get_db_conn", return_value=connection):
            result = app.sync_user_state(payload)

        self.assertEqual(result, {"status": "synced", "username": "demo"})
        self.assertTrue(connection.committed)
        self.assertIn("study_rated = FALSE", cursor.statements[1][0])
        self.assertNotIn("generating_model", cursor.statements[1][0])
        feedback_rows = [
            params for query, params in cursor.statements
            if "INSERT INTO user_feedback" in query
        ]
        self.assertEqual(
            feedback_rows,
            [
                ("demo", "org/hidden", False, True, None, True, False),
                ("demo", "org/rated", False, False, 0, True, True),
                ("demo", "org/saved", True, False, None, True, False),
                ("demo", "org/shared", True, True, 2, False, True),
            ],
        )
        self.assertIn("ON CONFLICT (username, repo_name) DO UPDATE", cursor.statements[2][0])
        self.assertIn("onboarding_completed = EXCLUDED.onboarding_completed", cursor.statements[0][0])

    def test_get_user_state_returns_only_explicit_study_ratings(self):
        profile = {
            "avatar_url": "https://example.test/avatar.png",
            "role_title": "Engineer",
            "selected_tags": ["python"],
            "signal_goals": ["semantic"],
            "workflow_query": "RAG tooling",
            "onboarding_completed": True,
        }
        feedback = [
            {
                "repo_name": "org/saved",
                "is_saved": True,
                "is_hidden": False,
                "relevance_score": None,
                "is_unfamiliar": True,
                "study_rated": False,
            },
            {
                "repo_name": "org/hidden",
                "is_saved": False,
                "is_hidden": True,
                "relevance_score": 2,
                "is_unfamiliar": False,
                "study_rated": True,
            },
        ]
        rows = [{**profile, **feedback_row} for feedback_row in feedback]
        cursor = FakeCursor(many_rows=[rows])
        connection = FakeConnection(cursor)

        with patch("app.get_db_conn", return_value=connection):
            result = app.get_user_state("DEMO")

        self.assertEqual(result["username"], "demo")
        self.assertEqual(result["profile"]["workflow_query"], "RAG tooling")
        self.assertEqual(result["watchlist"], ["org/saved"])
        self.assertEqual(result["hidden_repos"], ["org/hidden"])
        self.assertEqual(
            result["study_ratings"],
            {"org/hidden": {"relevance": 2, "novel": False}},
        )

    def test_get_user_state_returns_empty_defaults_for_new_user(self):
        cursor = FakeCursor(many_rows=[[]])
        connection = FakeConnection(cursor)

        with patch("app.get_db_conn", return_value=connection):
            result = app.get_user_state("new-user")

        self.assertEqual(
            result,
            {
                "username": "new-user",
                "profile": None,
                "watchlist": [],
                "hidden_repos": [],
                "study_ratings": {},
            },
        )

    def test_empty_username_is_rejected(self):
        with self.assertRaises(app.HTTPException) as error:
            app.get_user_state("   ")
        self.assertEqual(error.exception.status_code, 422)

    def test_relevance_score_is_limited_to_supported_range(self):
        with self.assertRaises(ValidationError):
            app.UserStatePayload(
                username="demo",
                study_ratings={"org/repo": {"relevance": 3}},
            )

    def test_legacy_feedback_route_marks_study_ratings(self):
        cursor = FakeCursor()
        connection = FakeConnection(cursor)
        payload = app.FeedbackPayload(
            username="demo",
            repo_name="org/repo",
            relevance_score=1,
        )

        with patch("app.get_db_conn", return_value=connection):
            result = app.record_feedback(payload)

        self.assertEqual(result, {"status": "recorded"})
        feedback_query, feedback_params = cursor.statements[1]
        self.assertIn("study_rated", feedback_query)
        self.assertTrue(feedback_params[7])
        self.assertTrue(feedback_params[-1])


if __name__ == "__main__":
    unittest.main()
