"""Flag endpoint tests using a synthetic admin and an in-memory table."""

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.admin.flags import with_app_flags
from app.auth.dependencies import FirebaseClaims, get_token_claims
from app.config import Settings, get_settings
from app.db import ConditionFailedError, DatabaseError
from app.db.models import Admin
from app.db.repository import AdminsRepository, ConfigRepository
from app.dependencies import get_database
from app.main import create_app
from test_repositories import MemoryDatabase


class AdminFlagsTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.repo = ConfigRepository(self.db)
        self.defaults = Settings(
            _env_file=None, current_cycle=2027, published_rounds="1", quiz_grace_seconds=15,
            enrollment_open=True, domain_selection_enabled=True,
        )
        now = datetime.now(timezone.utc)
        admin = Admin(
            id="admin1", name="Admin", email="admin@vitstudent.ac.in",
            created_at=now, last_modified_at=now,
        )
        AdminsRepository(self.db).create_admin(admin)
        self.uid = admin.id
        self.app = create_app()
        self.app.dependency_overrides[get_database] = lambda: self.db
        self.app.dependency_overrides[get_settings] = lambda: self.defaults
        self.app.dependency_overrides[get_token_claims] = lambda: FirebaseClaims(
            uid=self.uid, name=admin.name, email=admin.email,
            picture=None, sign_in_provider="google.com",
        )
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def test_requires_preloaded_admin(self):
        self.uid = "unlisted"
        payload = {"enrollment_open": False}
        self.assertEqual(self.client.put("/admin/flags", json=payload).status_code, 403)
        del self.app.dependency_overrides[get_token_claims]
        self.assertEqual(self.client.put("/admin/flags", json=payload).status_code, 401)
        self.assertIsNone(self.repo.get_app_flags())

    def test_first_write_uses_defaults_then_patches_only_requested_attributes(self):
        self.assertIsNone(self.repo.get_app_flags())
        response = self.client.put("/admin/flags", json={"enrollment_open": False})
        self.assertEqual(response.status_code, 200, response.text)
        first = response.json()
        self.assertFalse(first["enrollment_open"])
        self.assertEqual(first["current_cycle"], 2027)
        self.assertEqual(first["published_rounds"], "1")
        self.assertEqual(first["quiz_grace_seconds"], 15)
        self.assertTrue(first["domain_selection_enabled"])
        self.assertEqual(first["created_at"], first["last_modified_at"])
        with patch.object(self.db, "update_item", wraps=self.db.update_item) as update:
            response = self.client.put("/admin/flags", json={"quiz_grace_seconds": 0})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(set(update.call_args.args[2]), {"quiz_grace_seconds", "last_modified_at"})
        stored = self.repo.get_app_flags()
        self.assertEqual(response.json(), stored.model_dump(mode="json"))
        self.assertEqual(stored.quiz_grace_seconds, 0)
        self.assertFalse(stored.enrollment_open)
        self.assertEqual(response.json()["created_at"], first["created_at"])
        self.assertGreaterEqual(stored.last_modified_at, stored.created_at)

    def test_config_reads_flags_immediately_without_mutating_defaults(self):
        # A separate app instance shares the table and caches only the defaults.
        reader = create_app()
        reader.dependency_overrides[get_database] = lambda: self.db
        reader.dependency_overrides[get_settings] = lambda: self.defaults
        other = TestClient(reader)
        self.addCleanup(other.close)
        self.assertEqual(other.get("/config").json()["ongoing_cycle"], 2027)
        updates = {
            "current_cycle": 2028, "enrollment_open": False, "domain_selection_enabled": False,
            "published_rounds": [1, 2, 2], "quiz_grace_seconds": 30,
        }
        response = self.client.put("/admin/flags", json=updates)
        self.assertEqual(response.status_code, 200, response.text)
        with patch.object(self.db, "query", wraps=self.db.query) as query:
            config = other.get("/config").json()
        query.assert_any_call("APP_FLAGS", sk_eq="SELF", consistent_read=True)
        self.assertEqual(config["current_cycle"], 2028)
        self.assertIsNone(config["ongoing_cycle"])
        self.assertEqual(config["flags"], {"enrollment_open": False, "domain_selection_enabled": False})
        snapshot = with_app_flags(self.defaults, self.repo.get_app_flags())
        self.assertEqual(snapshot.published_round_list, [1, 2])
        self.assertEqual(snapshot.quiz_grace_seconds, 30)
        self.assertEqual(self.defaults.current_cycle, 2027)
        self.assertTrue(self.defaults.enrollment_open)
        self.assertEqual(self.defaults.published_round_list, [1])
        self.client.put("/admin/flags", json={"enrollment_open": True})
        self.assertEqual(other.get("/config").json()["ongoing_cycle"], 2028)
        self.assertFalse(snapshot.enrollment_open)

    def test_published_rounds_are_normalized_and_can_be_cleared(self):
        for value, expected in (("01, 2,1", "1,2"), ("", ""), ([1, 99], "1,99"), ([], "")):
            with self.subTest(value=value):
                response = self.client.put("/admin/flags", json={"published_rounds": value})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["published_rounds"], expected)
                self.assertEqual(self.repo.get_app_flags().published_rounds, expected)

    def test_storage_metadata_is_preserved_but_never_returned(self):
        self.client.put("/admin/flags", json={"enrollment_open": True})
        self.db.update_item("APP_FLAGS", "SELF", {"metadata": "private"})
        response = self.client.put("/admin/flags", json={"enrollment_open": False})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("metadata", response.json())
        self.assertEqual(self.db.get_item("APP_FLAGS", "SELF")["metadata"], "private")

    def test_invalid_stored_configuration_does_not_reopen_enrollment(self):
        self.db.put_item({"PK": "APP_FLAGS", "SK": "SELF", "enrollment_open": False})
        response = self.client.get("/config")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "database_unavailable"})

    def test_invalid_input_rejected_before_writing(self):
        for payload in (
            {}, {"unknown": True}, {"created_at": "2027-01-01"}, {"current_cycle": 27},
            {"current_cycle": "2027"}, {"quiz_grace_seconds": -1}, {"quiz_grace_seconds": True},
            {"enrollment_open": "false"}, {"domain_selection_enabled": 0},
            {"enrollment_open": True, "current_cycle": None}, {"published_rounds": None},
            {"published_rounds": [0]}, {"published_rounds": [True]}, {"published_rounds": ["1"]},
            {"published_rounds": "1,,2"}, {"published_rounds": "0"}, {"published_rounds": "100"},
        ):
            with self.subTest(payload=payload):
                response = self.client.put("/admin/flags", json=payload)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertIsNone(self.repo.get_app_flags())

    def test_concurrent_initialization_preserves_other_admin_changes(self):
        put = self.db.put_item

        def insert_first(item, **kwargs):
            put({**item, "enrollment_open": False, "quiz_grace_seconds": 50})
            put(item, **kwargs)

        with patch.object(self.db, "put_item", side_effect=insert_first):
            response = self.client.put("/admin/flags", json={"quiz_grace_seconds": 0})
        self.assertEqual(response.status_code, 200, response.text)
        stored = self.repo.get_app_flags()
        self.assertEqual(stored.quiz_grace_seconds, 0)
        self.assertFalse(stored.enrollment_open)

    def test_repeated_conditional_failure_returns_conflict(self):
        self.client.put("/admin/flags", json={"enrollment_open": True})
        with patch.object(self.db, "update_item", side_effect=ConditionFailedError()):
            response = self.client.put("/admin/flags", json={"enrollment_open": False})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertTrue(self.repo.get_app_flags().enrollment_open)

    def test_database_unavailable(self):
        with patch.object(self.db, "update_item", side_effect=DatabaseError("internal failure")):
            response = self.client.put("/admin/flags", json={"enrollment_open": False})
        self.assertEqual(response.status_code, 503, response.text)
        self.assertNotIn("internal failure", response.text)
        self.assertIsNone(self.repo.get_app_flags())
