"""Role boundaries for portal access, evaluation and role changes."""

import re
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from firebase_admin import auth, exceptions

from app.db import ConditionFailedError, DatabaseError
from app.db.models import Admin, Domain, RoundResult, RoundStatus, Subdomain
from app.db.repository import AdminsRepository, DomainsRepository
from test_admin_responses import LIST, REVIEW, QuizFixture
from test_round_endpoints import NOW

FIRST = REVIEW + "/score"
RESULT = "/admin/results/round/1/application/app-1"
ROLES = "/admin/admins"
CHANGE = ROLES + "/reviewer/role"


class AdminRoleTests(QuizFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.reviewer = replace(self.admin, uid="reviewer", email="reviewer@vitstudent.ac.in")
        self.admins = AdminsRepository(self.db)
        self.admins.create_admin(Admin(
            id="reviewer", name="Reviewer", email=self.reviewer.email,
            created_at=NOW, last_modified_at=NOW,
        ))
        self.active_claims = self.reviewer

    def close_fixture_round(self):
        # Existing submissions from before automatic grading was enabled.
        record = self.rounds.get_round(2027, 1)
        record.status = RoundStatus.CLOSED
        self.rounds.update_round(record)
        self.active_claims = self.reviewer

    def test_missing_and_unknown_roles_get_normal_read_access(self):
        record = self.db.items[("ADMIN#reviewer", "PROFILE")]
        record.pop("role")
        self.assertEqual(self.client.get("/admin/me").json()["user"]["role"], "admin")
        record["role"] = "unknown"
        self.assertEqual(self.client.get("/admin/me").json()["user"]["role"], "admin")
        for path in ("/admin/counts", "/admin/domains", "/admin/rounds", "/admin/flags",
                     "/admin/users", "/admin/candidates", "/admin/applications", LIST, REVIEW,
                     "/admin/results/round/1"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.client.get(ROLES).status_code, 403)
        self.assertEqual(self.client.put("/admin/flags", json={"enrollment_open": False}).status_code, 403)

    def test_every_other_admin_write_requires_god(self):
        allowed = {
            ("post", "/admin/login"), ("post", "/admin/logout"),
            ("post", "/admin/question"), ("put", "/admin/question/{id}"),
            ("delete", "/admin/question/{id}"),
            ("post", "/admin/applications/{application_id}/responses/round/{round_id}/score"),
            ("post", "/admin/round/{number}/configurations/{code}"),
            ("put", "/admin/round/{number}/configurations/{code}"),
            ("delete", "/admin/round/{number}/configurations/{code}"),
        }
        for path, operations in self.app.openapi()["paths"].items():
            if not path.startswith("/admin/"):
                continue
            for method in operations.keys() & {"post", "put", "patch", "delete"}:
                if (method, path) in allowed:
                    continue
                with self.subTest(path=path, method=method):
                    url = re.sub(r"\{[^}]+\}", "1", path)
                    response = self.client.request(method.upper(), url)
                    self.assertEqual(response.status_code, 403, response.text)
                    self.assertEqual(response.json()["detail"], "permission_denied")

    def test_regular_admin_manages_draft_round_configurations(self):
        self.active_claims = self.admin
        self.assertEqual(self.client.post("/admin/round/3").status_code, 201)
        domains = DomainsRepository(self.db)
        domains.create_domain(Domain(code="TECH", name="Tech", created_at=NOW, last_modified_at=NOW))
        domains.create_subdomain(Subdomain(domain_code="TECH", code="WEB", name="Web", created_at=NOW, last_modified_at=NOW))
        url = "/admin/round/3/configurations/WEB"
        self.active_claims = self.reviewer
        created = self.client.post(url, json={"mcq_count": 2, "subjective_count": 1})
        self.assertEqual(created.status_code, 201, created.text)
        listed = self.client.get("/admin/round/3/configurations")
        self.assertEqual(listed.status_code, 200, listed.text)
        self.assertEqual(listed.json()[0]["mcq_count"], 2)
        changed = self.client.put(url, json={"mcq_count": 3, "subjective_count": 1,
                                            "last_modified_at": created.json()["last_modified_at"]})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.active_claims = self.student
        denied = self.client.request("DELETE", url, json={"last_modified_at": changed.json()["last_modified_at"]})
        self.assertEqual(denied.status_code, 403)
        self.active_claims = self.reviewer
        removed = self.client.request("DELETE", url, json={"last_modified_at": changed.json()["last_modified_at"]})
        self.assertEqual(removed.status_code, 204, removed.text)
        self.assertEqual(self.client.get("/admin/round/3/configurations").json(), [])

    def test_change_role_refreshes_permissions_and_rejects_self_or_stale_changes(self):
        target = self.admins.get_admin("reviewer")
        payload = {"role": "god", "last_modified_at": target.last_modified_at.isoformat()}
        self.assertEqual(self.client.put(CHANGE, json=payload).status_code, 403)
        self.active_claims = self.admin
        self.assertEqual(self.client.put(ROLES + "/staff/role", json={**payload, "role": "admin"}).status_code, 409)
        self.assertEqual(self.client.put(CHANGE, json={**payload, "role": "other"}).status_code, 422)
        promoted = self.client.put(CHANGE, json=payload)
        self.assertEqual(promoted.status_code, 200, promoted.text)
        self.assertEqual(promoted.json()["role"], "god")
        self.active_claims = self.reviewer
        self.assertEqual(self.client.get("/admin/me").json()["user"]["role"], "god")
        accounts = self.client.get(ROLES).json()
        self.assertEqual({a["id"] for a in accounts}, {"staff", "reviewer"})
        self.assertTrue(all("firebase_uid" not in a for a in accounts))
        self.active_claims = self.admin
        payload["role"] = "admin"
        self.assertEqual(self.client.put(CHANGE, json=payload).status_code, 409)
        payload["last_modified_at"] = promoted.json()["last_modified_at"]
        self.assertEqual(self.client.put(CHANGE, json=payload).status_code, 200)
        self.active_claims = self.reviewer
        self.assertEqual(self.client.get(ROLES).status_code, 403)
        self.assertEqual(self.client.get("/admin/me").json()["user"]["role"], "admin")

    def test_simultaneous_demotions_cannot_remove_both_super_admins(self):
        owner = self.admins.get_admin("staff")
        other = self.admins.change_role(owner, self.admins.get_admin("reviewer"), "god")
        self.admins.change_role(owner, other, "admin")
        with self.assertRaises(ConditionFailedError):
            self.admins.change_role(other, owner, "admin")
        self.assertEqual(self.admins.get_admin("staff").role, "god")

    def test_only_god_can_add_admin_and_cannot_supply_uid_or_role(self):
        payload = {"name": "New Admin", "email": "staff2@vitstudent.ac.in"}
        with patch("app.api.admin_roles.get_or_create_admin_identity") as firebase:
            self.assertEqual(self.client.post(ROLES, json=payload).status_code, 403)
            self.active_claims = self.admin
            for change in ({"role": "god"}, {"uid": "staff"}, {"password": "unused"},
                           {"name": "   "}, {"email": "invalid"}, {"email": "new@example.org"}):
                self.assertEqual(self.client.post(ROLES, json={**payload, **change}).status_code, 422)
            self.assertEqual(self.client.post(ROLES, json={**payload, "email": self.reviewer.email}).status_code, 409)
            firebase.assert_not_called()

    @patch("app.auth.firebase.init_firebase")
    def test_new_admin_uses_generated_uid_and_verified_matching_email(self, init):
        self.active_claims = self.admin
        email = "new@vitstudent.ac.in"
        payload = {"name": "  New Admin  ", "email": email.upper()}
        identity = SimpleNamespace(uid="new-uid", email=email, disabled=False)
        with patch.object(auth, "get_user_by_email", side_effect=auth.UserNotFoundError("new")), \
             patch.object(auth, "create_user", return_value=identity) as create:
            added = self.client.post(ROLES, json=payload)
            self.assertEqual(added.status_code, 201, added.text)
            self.assertEqual(added.json()["role"], "admin")
            self.assertEqual(added.json()["id"], identity.uid)
            self.assertEqual(self.client.post(ROLES, json=payload).status_code, 409)
            create.assert_called_once_with(email=email, display_name="New Admin", app=init.return_value)
        self.active_claims = replace(self.reviewer, uid=identity.uid)
        self.assertEqual(self.client.get("/admin/me").status_code, 403)
        self.active_claims = replace(self.active_claims, email=email)
        self.assertEqual(self.client.get("/admin/me").json()["user"]["role"], "admin")
        self.assertEqual(self.client.get(ROLES).status_code, 403)

    @patch("app.auth.firebase.init_firebase")
    def test_existing_firebase_account_and_retry_after_db_failure(self, _init):
        self.active_claims = self.admin
        payload = {"name": "Existing User", "email": "existing@vitstudent.ac.in"}
        account = SimpleNamespace(uid="linked", email=payload["email"], disabled=False)
        with patch.object(auth, "get_user_by_email", return_value=account), \
             patch.object(auth, "create_user") as create:
            with patch.object(self.db, "transact_write", side_effect=DatabaseError("offline")):
                self.assertEqual(self.client.post(ROLES, json=payload).status_code, 503)
            self.assertIsNone(self.admins.get_admin(account.uid))
            added = self.client.post(ROLES, json=payload)
            self.assertEqual(added.status_code, 201, added.text)
            self.assertEqual(added.json()["id"], account.uid)
            create.assert_not_called()
        with self.assertRaises(ConditionFailedError):
            self.admins.add_admin(self.admins.get_admin("staff"), account.uid, "Overwrite", account.email)
        self.assertEqual(self.admins.get_admin(account.uid).name, payload["name"])

    @patch("app.auth.firebase.init_firebase")
    def test_duplicate_firebase_creation_race_reuses_the_winning_uid(self, _init):
        self.active_claims = self.admin
        email = "racing@vitstudent.ac.in"
        account = SimpleNamespace(uid="existing-uid", email=email, disabled=False)
        with (
            patch.object(auth, "get_user_by_email", side_effect=[auth.UserNotFoundError("new"), account]),
            patch.object(auth, "create_user", side_effect=auth.EmailAlreadyExistsError("taken", None, None)),
        ):
            added = self.client.post(ROLES, json={"name": "Reviewer", "email": email})
        self.assertEqual(added.status_code, 201, added.text)
        self.assertEqual(added.json()["id"], account.uid)

    @patch("app.auth.firebase.init_firebase")
    def test_admin_add_fails_closed_on_firebase_errors_or_demotion(self, _init):
        self.active_claims = self.admin
        payload = {"name": "New", "email": "new@vitstudent.ac.in"}
        account = SimpleNamespace(uid="new", email=payload["email"], disabled=True)
        with patch.object(auth, "get_user_by_email", side_effect=exceptions.UnavailableError("offline")):
            self.assertEqual(self.client.post(ROLES, json=payload).status_code, 503)
        with patch.object(auth, "get_user_by_email", return_value=account):
            self.assertEqual(self.client.post(ROLES, json=payload).status_code, 409)
        def demote(*args, **kwargs):
            self.admins.update_admin("staff", {"role": "admin"})
            account.disabled = False
            return account
        with patch.object(auth, "get_user_by_email", side_effect=demote):
            self.assertEqual(self.client.post(ROLES, json=payload).status_code, 403)
        self.assertIsNone(self.admins.get_admin(account.uid))

    def test_first_score_is_fixed_for_mcqs_and_zero_is_final_for_regular_admins(self):
        self.start_and_answer()
        # Emulate a legacy submission that predates automatic scoring.
        self.db.items.pop((self.results._pk(2027, 1), self.results._sk("app-1")))
        self.active_claims = self.reviewer
        payload = {"user_id": "u1", "score": 0}
        self.assertTrue(self.client.get(REVIEW).json()["can_score"])
        self.close_fixture_round()
        self.assertTrue(self.client.get(REVIEW).json()["can_score"])
        wrong = self.client.post(FIRST, json={**payload, "score": 1})
        self.assertEqual(wrong.json()["detail"], "mcq_score_fixed")
        saved = self.client.post(FIRST, json=payload)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()["score"], 0)
        self.assertFalse(self.client.get(REVIEW).json()["can_score"])
        payload["score"] = 4
        self.assertEqual(self.client.post(FIRST, json=payload).json()["detail"], "score_already_recorded")
        self.assertEqual(self.client.post(RESULT, json=payload).status_code, 403)
        self.assertEqual(self.client.get(REVIEW).json()["result"]["score"], 0)
        self.active_claims = self.admin
        self.assertEqual(self.client.post(RESULT, json=payload).json()["score"], 4)

    def test_no_submission_and_student_access_are_denied(self):
        self.close_fixture_round()
        payload = {"user_id": "u1", "score": 2}
        self.assertFalse(self.client.get(REVIEW).json()["can_score"])
        self.assertEqual(self.client.post(FIRST, json=payload).json()["detail"], "no_submitted_answers")
        self.active_claims = self.student
        self.assertEqual(self.client.post(FIRST, json=payload).status_code, 403)

    def test_competing_first_score_never_overwrites_the_winner(self):
        self.seed_response("app-1", "q001")
        self.close_fixture_round()
        write = self.db.transact_write

        def another_reviewer_first(actions):
            self.results.create_result(RoundResult(
                cycle=2027, round_number=1, application_id="app-1",
                score=7, status="pending", created_at=NOW, last_modified_at=NOW,
            ), user_id="u1")
            return write(actions)

        with patch.object(self.db, "transact_write", side_effect=another_reviewer_first):
            response = self.client.post(FIRST, json={"user_id": "u1", "score": 1})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.client.get(REVIEW).json()["result"]["score"], 7)
