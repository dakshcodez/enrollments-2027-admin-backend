"""Exercise the admin application routes through FastAPI and the real repositories."""

from unittest.mock import patch

from app.api.admin_applications import router
from app.api.admin_flags import router as flags_router
from app.auth.dependencies import get_token_claims
from app.db import DatabaseError
from app.db.models import Application, Response, RoundAttempt, Subdomain
from app.db.repository import (
    ApplicationsRepository,
    AttemptsRepository,
    DomainsRepository,
    ResponsesRepository,
)
from test_admin_endpoints import NOW, AdminEndpointsTestCase

ROOT = "/admin/applications"
DETAIL = f"{ROOT}/u1-CC"
USER = f"{ROOT}/user/u1"
SUBDOMAIN = f"{ROOT}/subdomain/CC"
AUDIT_PK = "CYCLE#2027#APPL#u1-CC"
STAMPS = {"created_at": NOW, "last_modified_at": NOW}


class ApplicationAdminTests(AdminEndpointsTestCase):
    def setUp(self):
        super().setUp()
        self.app.include_router(router)
        self.apps = ApplicationsRepository(self.db)
        self.apps.create_application(Application(
            id="past", user_id="u1", cycle=2026, domain_code="TECH", subdomain_code="CC",
            **STAMPS,
        ))

    def page(self, path=ROOT, **params):
        return self.check(self.client.get(path, params=params), 200)

    def test_lists_are_paginated_current_cycle_and_hide_firebase_identifier(self):
        for path, ids in (
            (ROOT, ["u1-CC", "u1-WEB", "u2-CC", "u3-CC"]),
            (USER, ["u1-CC", "u1-WEB"]),
            (SUBDOMAIN, ["u1-CC", "u2-CC", "u3-CC"]),
        ):
            with self.subTest(path=path):
                response = self.page(path)
                self.assertEqual([item["id"] for item in response["items"]], ids)
                self.assertEqual(response["items"][0]["user"]["reg_no"], "25BCE2340")
                self.assertNotIn("firebase_uid", str(response))
                page = self.page(path, page=2, page_size=1)
                self.assertEqual(page["total"], len(ids))
                self.assertEqual(page["total_pages"], len(ids))
                self.assertEqual(page["items"][0]["id"], ids[1])
                self.assertEqual(self.page(path, page=99)["items"], [])

    def test_current_cycle_changes_immediately_for_every_route(self):
        self.app.include_router(flags_router)
        self.check(self.client.put("/admin/flags", json={"current_cycle": 2026}), 200)
        for path in (ROOT, USER, SUBDOMAIN):
            self.assertEqual([item["id"] for item in self.page(path)["items"]], ["past"])
        self.check(self.client.get(DETAIL), 404, "application_not_found")
        self.check(self.client.put(DETAIL, json={"status": "accepted"}), 404, "application_not_found")
        self.check(self.client.put(f"{ROOT}/past", json={"status": "accepted"}), 200)
        self.assertEqual(self.check(self.client.get(f"{ROOT}/past"), 200)["status"], "accepted")

    def test_search_and_combined_filters(self):
        self.db.update_item("USER#u1", "PROFILE", {"name": "Jaya", "mobile_no": "9876543210"})
        self.check(self.client.put(DETAIL, json={"status": "accepted"}), 200)
        for search in ("jAya", "25bce2340", "u1@VITSTUDENT", "98765432"):
            self.assertEqual(self.page(q=search)["total"], 2)
        self.assertEqual(self.page(q="u1-web")["total"], 1)
        self.assertEqual(self.page(domain="TECH", subdomain="WEB")["total"], 1)
        self.assertEqual(self.page(domain="TECH", subdomain="WEB", status="accepted")["total"], 0)
        self.assertEqual(self.page(ROOT, status="in_progress")["total"], 3)
        for path in (ROOT, USER, SUBDOMAIN):
            result = self.page(path, status="accepted", q="JaYa")
            self.assertEqual([item["id"] for item in result["items"]], ["u1-CC"])

    def test_valid_empty_subdomain_and_missing_resources(self):
        DomainsRepository(self.db).create_subdomain(Subdomain(
            code="NEW", name="New", domain_code="TECH", **STAMPS,
        ))
        self.assertEqual(self.page(f"{ROOT}/subdomain/NEW")["total"], 0)
        self.check(self.client.get(f"{ROOT}/subdomain/NO"), 404, "subdomain_not_found")
        self.check(self.client.get(f"{ROOT}/user/NO"), 404, "user_not_found")
        for app_id in ("NO", "past"):
            path = f"{ROOT}/{app_id}"
            self.check(self.client.get(path), 404, "application_not_found")
            self.check(self.client.put(path, json={"status": "accepted"}), 404, "application_not_found")
        self.assertEqual(self.apps.get_application("u1", 2026, "past").status, "in_progress")

    def test_detail_has_round_attempts_and_results_without_answers(self):
        self.closed_round()
        self.check(self.client.post("/admin/round/2"), 201)
        self.check(self.post_score("u1-CC", 8), 200)
        identifiers = dict(cycle=2027, round_number=1, application_id="u1-CC")
        AttemptsRepository(self.db).create_attempt(RoundAttempt(
            **identifiers, **STAMPS, question_ids=["q1"], started_at=NOW,
        ))
        ResponsesRepository(self.db, self.apps).create_response(Response(
            **identifiers, **STAMPS, id="q1", response="private-answer",
        ))
        detail = self.check(self.client.get(DETAIL), 200)
        self.assertEqual(detail["user"]["email"], "u1@vitstudent.ac.in")
        self.assertNotIn("firebase_uid", str(detail))
        self.assertNotIn("private-answer", str(detail))
        self.assertEqual(detail["domain"]["name"], "Tech")
        self.assertEqual(detail["subdomain"]["code"], "CC")
        first, second = detail["rounds"]
        self.assertEqual(first["attempt"]["question_ids"], ["q1"])
        self.assertEqual(first["result"]["score"], 8)
        self.assertEqual(first["result"]["status"], "pending")
        self.assertEqual(second, {"number": 2, "status": "draft", "attempt": None, "result": None})
        other = self.check(self.client.get(f"{ROOT}/u1-WEB"), 200)
        self.assertIsNone(other["rounds"][0]["attempt"])
        self.assertIsNone(other["rounds"][0]["result"])

    def test_all_status_transitions_are_audited_and_idempotent(self):
        self.apps.mark_activity_started("u1", 2027, "u1-CC")
        previous = "in_progress"
        transitions = ["accepted", "rejected", "in_progress", "rejected", "accepted", "in_progress"]
        for count, status in enumerate(transitions, 1):
            response = self.check(self.client.put(DETAIL, json={
                "status": status, "expected_status": previous,
            }), 200)
            self.assertEqual(response["status"], status)
            duplicate = self.check(self.client.put(DETAIL, json={"status": status}), 200)
            self.assertEqual(duplicate, response)
            row = self.db.get_item("USER#u1", "CYCLE#2027#APPL#u1-CC")
            self.assertTrue(row["withdrawal_locked"])
            self.assertIn(f"#STATUS#{status.upper()}#", row["GSI1SK"])
            self.assertEqual(row["GSI2PK"], f"CYCLE#2027#STATUS#{status.upper()}")
            history = self.db.query(AUDIT_PK, sk_begins_with="STATUS#")
            self.assertEqual(len(history), count)
            self.assertEqual(history[-1]["admin_id"], "admin1")
            self.assertEqual(history[-1]["user_id"], "u1")
            self.assertEqual(history[-1]["from_status"], previous)
            self.assertEqual(history[-1]["to_status"], status)
            self.assertEqual(history[-1]["changed_at"], row["last_modified_at"])
            previous = status

    def test_stale_decision_and_concurrent_edit_are_conflicts_without_audit(self):
        self.check(self.client.put(DETAIL, json={
            "status": "accepted", "expected_status": "rejected",
        }), 409, "application_changed")
        write = self.db.transact_write

        def concurrent_edit(actions):
            self.apps.update_application_status("u1", 2027, "u1-CC", "rejected")
            write(actions)

        with patch.object(self.db, "transact_write", side_effect=concurrent_edit):
            self.check(self.client.put(DETAIL, json={"status": "accepted"}), 409, "application_changed")
        self.assertEqual(self.apps.get_application_by_id(2027, "u1-CC").status, "rejected")
        self.assertEqual(self.db.query(AUDIT_PK), [])

    def test_audit_write_conflict_rolls_back_decision(self):
        write = self.db.transact_write

        def collide_with_audit(actions):
            audit = actions[1]["Put"]["Item"]
            self.db.put_item({"PK": audit["PK"], "SK": audit["SK"], "admin_id": "other"})
            write(actions)

        with patch.object(self.db, "transact_write", side_effect=collide_with_audit):
            self.check(self.client.put(DETAIL, json={"status": "rejected"}), 409, "application_changed")
        self.assertEqual(self.apps.get_application_by_id(2027, "u1-CC").status, "in_progress")
        self.assertEqual(self.db.query(AUDIT_PK)[0]["admin_id"], "other")

    def test_ambiguous_legacy_identifier_prevents_access_or_mutation(self):
        self.apps.create_application(Application(
            id="u1-CC", user_id="u2", cycle=2027, domain_code="TECH", subdomain_code="WEB",
            **STAMPS,
        ))
        self.check(self.client.get(DETAIL), 409, "ambiguous_application_id")
        self.check(self.client.put(DETAIL, json={"status": "accepted"}), 409, "ambiguous_application_id")
        self.assertEqual(self.db.query(AUDIT_PK), [])

    def test_validation_and_database_failure(self):
        for params in ({"page": 0}, {"page_size": 101}, {"status": "invalid"}, {"domain": " "}):
            self.check(self.client.get(ROOT, params=params), 422)
        for payload in ({}, {"status": "pending"}, {"status": "accepted", "admin_id": "spoof"}):
            self.check(self.client.put(DETAIL, json=payload), 422)
        with patch.object(self.db, "transact_write", side_effect=DatabaseError("unavailable")):
            self.check(self.client.put(DETAIL, json={"status": "accepted"}), 503, "database_unavailable")
        self.assertEqual(self.db.query(AUDIT_PK), [])
        self.assertEqual(self.apps.get_application_by_id(2027, "u1-CC").status, "in_progress")

    def test_every_route_requires_a_verified_admin(self):
        self.uid = "u1"
        for status, detail in ((403, "not_listed"), (401, "missing_token")):
            if status == 401:
                del self.app.dependency_overrides[get_token_claims]
            for path in (ROOT, USER, SUBDOMAIN, DETAIL):
                self.check(self.client.get(path), status, detail)
            self.check(self.client.put(DETAIL, json={"status": "accepted"}), status, detail)
        self.assertEqual(self.db.query(AUDIT_PK), [])
