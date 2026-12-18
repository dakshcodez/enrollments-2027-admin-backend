"""Admin access checks through the assembled application, with offline Firebase tokens."""

import re
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.auth.firebase import (
    FirebaseConfigurationError,
    TokenVerificationError,
    TokenVerificationUnavailable,
)
from app.config import Settings, get_settings
from app.db import DatabaseError
from app.db.models import Admin
from app.db.repository import AdminsRepository
from app.dependencies import get_database
from app.main import create_app
from test_repositories import MemoryDatabase


HEADERS = {"Authorization": "Bearer test-token"}
CLAIMS = {
    "uid": "firebase-1",
    "email": "admin@vitstudent.ac.in",
    "email_verified": True,
    "name": "Google Name",
    "picture": "https://example.org/avatar.png",
    "firebase": {"sign_in_provider": "google.com"},
}
AUTH_ROUTES = (("POST", "/admin/login"), ("GET", "/admin/me"))


class AdminAuthTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.app = create_app()
        self.app.dependency_overrides[get_database] = lambda: self.db
        self.app.dependency_overrides[get_settings] = lambda: Settings(
            _env_file=None, allowed_email_domains="vitstudent.ac.in", current_cycle=2027
        )
        verifier = patch("app.auth.dependencies.verify_id_token", return_value=CLAIMS)
        self.verify = verifier.start()
        self.addCleanup(verifier.stop)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def _create_admin(self, admin_id, firebase_uid=None):
        now = datetime.now(timezone.utc)
        return AdminsRepository(self.db).create_admin(
            Admin(
                id=admin_id, firebase_uid=firebase_uid, name="Stored Admin", email=CLAIMS["email"],
                created_at=now, last_modified_at=now,
            )
        )

    def _assert_registered(self, admin):
        for method, path in AUTH_ROUTES:
            with self.subTest(path=path):
                response = self.client.request(method, path, headers=HEADERS)
                self.assertEqual(response.status_code, 200, response.text)
                self.verify.assert_called_with("test-token")
                body = response.json()
                self.assertEqual(body["status"], "registered")
                self.assertEqual(body["user"], admin.model_dump(mode="json", exclude={"firebase_uid"}))
                self.assertIsNone(body["profile"])
        response = self.client.get("/admin/rounds", headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)

    def test_uid_keyed_admin_can_login_and_use_admin_routes(self):
        self._assert_registered(self._create_admin(CLAIMS["uid"]))

    def test_linked_admin_can_login_and_use_admin_routes(self):
        self._assert_registered(self._create_admin("staff-1", firebase_uid=CLAIMS["uid"]))

    def test_an_admin_id_matching_the_token_cannot_override_a_different_link(self):
        self._create_admin(CLAIMS["uid"], firebase_uid="another-uid")
        response = self.client.post("/admin/login", headers=HEADERS)
        self.assertEqual(response.json()["status"], "not_listed")
        self.assertEqual(self.client.get("/admin/rounds", headers=HEADERS).status_code, 403)

    def test_stale_index_entry_does_not_grant_access(self):
        previous = self._create_admin("staff-1", firebase_uid=CLAIMS["uid"])
        self.db.update_item("ADMIN#staff-1", "PROFILE", {"firebase_uid": "changed"})
        with patch.object(AdminsRepository, "get_admin_by_firebase_uid", return_value=previous):
            response = self.client.get("/admin/rounds", headers=HEADERS)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "not_listed")

    def test_unlisted_user_receives_google_profile_without_self_registration(self):
        response = self.client.post("/admin/login", headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertEqual(body["status"], "not_listed")
        self.assertIsNone(body["user"])
        self.assertEqual(body["profile"], {k: CLAIMS[k] for k in ("name", "email", "picture")})
        response = self.client.get("/admin/me", headers=HEADERS)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json(), {"detail": "not_listed"})
        self.assertEqual(self.db.items, {})

    def test_missing_or_invalid_bearer_token(self):
        for method, path in AUTH_ROUTES:
            with self.subTest(path=path):
                for headers in ({}, {"Authorization": "Basic test-token"}):
                    response = self.client.request(method, path, headers=headers)
                    self.assertEqual(response.status_code, 401, response.text)
                    self.assertEqual(response.headers["www-authenticate"], "Bearer")
                    self.assertEqual(response.json()["detail"], "missing_token")
                self.verify.assert_not_called()
                self.verify.side_effect = TokenVerificationError()
                response = self.client.request(method, path, headers=HEADERS)
                self.assertEqual(response.status_code, 401, response.text)
                self.assertEqual(response.headers["www-authenticate"], "Bearer")
                self.assertEqual(response.json()["detail"], "invalid_token")
                self.verify.reset_mock(side_effect=True)

    def test_provider_and_verified_email_policy_applies_even_to_preloaded_admins(self):
        self._create_admin(CLAIMS["uid"])
        for overrides, expected in (
            ({"firebase": {"sign_in_provider": "password"}}, "google_sign_in_required"),
            ({"firebase": None}, "google_sign_in_required"),
            ({"email_verified": False}, "email_not_verified"),
            ({"email": None}, "email_not_verified"),
            ({"email": "admin@vitstudent.ac.in.example.org"}, "email_domain_not_allowed"),
        ):
            self.verify.return_value = {**CLAIMS, **overrides}
            for method, path in AUTH_ROUTES:
                with self.subTest(path=path, overrides=overrides):
                    response = self.client.request(method, path, headers=HEADERS)
                    self.assertEqual(response.status_code, 403, response.text)
                    self.assertEqual(response.json()["detail"], expected)

    def test_auth_and_database_failures_do_not_expose_provider_details(self):
        for error in (TokenVerificationUnavailable, FirebaseConfigurationError):
            with self.subTest(error=error):
                self.verify.side_effect = error("internal failure")
                response = self.client.post("/admin/login", headers=HEADERS)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json(), {"detail": "auth_unavailable"})
        self.verify.side_effect = None
        with patch.object(self.db, "get_item", side_effect=DatabaseError("internal failure")):
            response = self.client.get("/admin/me", headers=HEADERS)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "database_unavailable"})

    def test_every_admin_operation_rejects_missing_and_unlisted_credentials(self):
        operations = {
            (method.upper(), path)
            for path, methods in self.app.openapi()["paths"].items()
            if path.startswith("/admin/")
            for method in methods
            if method in {"get", "post", "put", "patch", "delete"}
        } - set(AUTH_ROUTES)
        self.assertIn(("PUT", "/admin/flags"), operations)
        for method, path in sorted(operations):
            url = re.sub(r"\{[^}]+\}", "1", path)
            for headers, code, detail in (({}, 401, "missing_token"), (HEADERS, 403, "not_listed")):
                with self.subTest(method=method, path=path, code=code):
                    response = self.client.request(method, url, headers=headers)
                    self.assertEqual(response.status_code, code, response.text)
                    self.assertEqual(response.json()["detail"], detail)
        self.assertEqual(self.db.items, {})
