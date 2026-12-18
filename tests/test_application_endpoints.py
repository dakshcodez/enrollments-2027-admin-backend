"""Application routes tested through FastAPI and the real repository classes."""

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from boto3.dynamodb.conditions import AttributeBase
from fastapi.testclient import TestClient

from app.auth.dependencies import get_current_user
from app.config import Settings, get_settings
from app.db import ConditionFailedError, DatabaseError
from app.db.models import Application, ApplicationStatus, Domain, Question, QuestionType, Response, ResultStatus, Round, RoundAttempt, RoundResult, RoundStatus, Subdomain, User
from app.db.repository import ApplicationsRepository, AttemptsRepository, DomainsRepository, QuestionsRepository, ResponsesRepository, ResultsRepository, RoundsRepository, UsersRepository
from app.dependencies import get_database
from app.main import create_app
from test_repositories import MemoryDatabase


NOW = datetime.now(timezone.utc)


def _matches_write_condition(item, condition):
    """Evaluate the conditional writes used by withdrawal against stored values."""
    expression = condition.get_expression()
    values = expression["values"]
    if expression["operator"] == "AND":
        return all(_matches_write_condition(item, value) for value in values)
    if expression["operator"] == "attribute_not_exists":
        return values[0].name not in item
    if expression["operator"] == "=":
        attribute, value = values
        if isinstance(attribute, AttributeBase):
            return item.get(attribute.name) == value
    raise NotImplementedError(expression["operator"])


class ApplicationTestDatabase(MemoryDatabase):
    """Add actual condition evaluation for the withdrawal/attempt race tests."""

    def update_item(self, pk, sk, updates, must_exist=True, condition=None):
        item = self.items.get((pk, sk), {})
        if condition is not None and not _matches_write_condition(item, condition):
            raise ConditionFailedError("Condition check failed")
        return super().update_item(pk, sk, updates, must_exist, condition)

    def delete_item(self, pk, sk, condition=None):
        item = self.items.get((pk, sk), {})
        if condition is not None and not _matches_write_condition(item, condition):
            raise ConditionFailedError("Condition check failed")
        self.items.pop((pk, sk), None)


class ApplicationEndpointsTests(unittest.TestCase):
    def setUp(self):
        self.db = ApplicationTestDatabase()
        self.settings = Settings(current_cycle=2027, enrollment_open=True,
                                 domain_selection_enabled=True, published_rounds="")
        self.user = User(id="u1", username="student", name="Student", reg_no="25BCE2349",
                         email="student@vitstudent.ac.in", mobile_no="9876543210",
                         created_at=NOW, last_modified_at=NOW)
        self.app = create_app()
        self.app.dependency_overrides[get_database] = lambda: self.db
        self.app.dependency_overrides[get_settings] = lambda: self.settings
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(self.app)
        self.apps = ApplicationsRepository(self.db)
        UsersRepository(self.db).create_user(self.user)
        domains = DomainsRepository(self.db)
        domains.create_domain(Domain(code="TECH", name="Tech", created_at=NOW, last_modified_at=NOW))
        domains.create_subdomain(Subdomain(domain_code="TECH", code="WEB", name="Web",
                                           created_at=NOW, last_modified_at=NOW))

    def seed_application(self, id="app-1", user_id="u1", cycle=2027):
        return self.apps.create_application(Application(
            id=id, user_id=user_id, cycle=cycle, domain_code="TECH", subdomain_code="WEB",
            created_at=NOW, last_modified_at=NOW,
        ))

    def test_creation_and_duplicate(self):
        response = self.client.post("/application", json={"domain": "TECH", "subdomain": "WEB"})
        self.assertEqual(response.status_code, 201, response.text)
        saved = self.apps.get_application("u1", 2027, response.json()["id"])
        self.assertEqual(saved.user_id, "u1")
        self.assertEqual(response.json()["status"], "in_progress")
        self.assertTrue(self.db.items[("USER#u1", "PROFILE")]["application_revision"])
        self.assertEqual(self.client.post("/application", json={"domain": "TECH", "subdomain": "WEB"}).status_code, 409)

    def test_profile_deleted_during_submission(self):
        self.db.delete_item("USER#u1", "PROFILE")
        response = self.client.post("/application", json={"domain": "TECH", "subdomain": "WEB"})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()["detail"], "profile_changed")
        self.assertFalse(self.apps.has_applications_for_user("u1"))
        self.assertIsNone(self.db.get_item("USER#u1", "PROFILE"))

    def test_selection_flags_and_catalog(self):
        payload = {"domain": "TECH", "subdomain": "WEB"}
        self.settings.enrollment_open = False
        self.assertEqual(self.client.post("/application", json=payload).status_code, 403)
        self.settings.enrollment_open = True
        self.settings.domain_selection_enabled = False
        self.assertEqual(self.client.post("/application", json=payload).status_code, 403)
        self.settings.domain_selection_enabled = True
        for payload in ({"domain": "OTHER", "subdomain": "WEB"}, {"domain": "TECH", "subdomain": "OTHER"}):
            self.assertEqual(self.client.post("/application", json=payload).status_code, 400)

    def test_no_client_identity_or_cycle_override(self):
        for extra in ({"user_id": "u2"}, {"cycle": 2026}, {"status": "accepted"}):
            response = self.client.post("/application", json={"domain": "TECH", "subdomain": "WEB", **extra})
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.post("/application", json={"domain": " ", "subdomain": "WEB"}).status_code, 422)

    def test_list_only_owned_applications_across_cycles(self):
        first = self.seed_application()
        self.seed_application("other", "u2")
        old = self.seed_application("old", cycle=2026)
        response = self.client.get("/application")
        self.assertEqual(response.status_code, 200)
        self.assertEqual({a["id"] for a in response.json()}, {first.id, old.id})

    def test_dashboard_hides_unpublished_results_and_drafts(self):
        application = self.seed_application()
        self.seed_application("other", "u2")
        rounds = RoundsRepository(self.db)
        for number, status in ((1, RoundStatus.CLOSED), (2, RoundStatus.ACTIVE), (3, RoundStatus.DRAFT)):
            rounds.create_round(Round(cycle=2027, number=number, status=status,
                                       created_at=NOW, last_modified_at=NOW))
        ResultsRepository(self.db).create_result(RoundResult(
            cycle=2027, round_number=1, application_id=application.id, score=9,
            status=ResultStatus.QUALIFIED, created_at=NOW, last_modified_at=NOW,
        ), "u1")
        response = self.client.get("/dashboard")
        self.assertEqual(response.status_code, 200, response.text)
        entries = response.json()["applications"]
        self.assertEqual(len(entries), 1)
        self.assertEqual([r["number"] for r in entries[0]["rounds"]], [1, 2])
        self.assertIsNone(entries[0]["rounds"][0]["result"])
        self.settings.published_rounds = "1"
        first = self.client.get("/dashboard").json()["applications"][0]["rounds"][0]
        self.assertEqual(first["state"], "qualified")
        self.assertEqual(first["result"]["score"], 9)

    def test_authentication_required(self):
        self.app.dependency_overrides.pop(get_current_user)
        self.assertEqual(self.client.get("/application").status_code, 401)
        self.assertEqual(self.client.get("/dashboard").status_code, 401)
        self.assertEqual(self.client.post("/application", json={"domain": "TECH", "subdomain": "WEB"}).status_code, 401)

    def test_database_failure_is_503(self):
        with patch.object(self.apps.__class__, "get_applications_from_user", side_effect=DatabaseError("offline")):
            self.assertEqual(self.client.get("/application").status_code, 503)
            self.assertEqual(self.client.get("/dashboard").status_code, 503)

    def test_withdrawal_deletes_application_and_allows_reselection(self):
        payload = {"domain": "TECH", "subdomain": "WEB"}
        created = self.client.post("/application", json=payload).json()
        response = self.client.delete(f"/application/{created['id']}")
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual(response.content, b"")
        self.assertIsNone(self.apps.get_application("u1", 2027, created["id"]))
        self.assertEqual(self.client.get("/application").json(), [])
        self.assertEqual(self.client.get("/dashboard").json(), {"applications": []})
        self.assertEqual(self.client.delete(f"/application/{created['id']}").status_code, 404)
        self.assertEqual(self.client.post("/application", json=payload).status_code, 201)

    def test_withdrawal_requires_authentication_and_ownership(self):
        self.seed_application("owned")
        self.seed_application("other", "u2")
        for application_id in ("other", "missing"):
            response = self.client.delete(f"/application/{application_id}")
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["detail"], "application_not_found")
        self.assertIsNotNone(self.apps.get_application("u2", 2027, "other"))
        self.app.dependency_overrides.pop(get_current_user)
        self.assertEqual(self.client.delete("/application/owned").status_code, 401)

    def test_withdrawal_requires_current_cycle_and_open_selection(self):
        self.seed_application()
        self.seed_application("old", cycle=2026)
        response = self.client.delete("/application/old")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"], "inactive_cycle")
        for setting, detail in (("enrollment_open", "enrollment_closed"),
                                ("domain_selection_enabled", "domain_selection_disabled")):
            with self.subTest(setting=setting):
                setattr(self.settings, setting, False)
                response = self.client.delete("/application/app-1")
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["detail"], detail)
                setattr(self.settings, setting, True)
        self.assertIsNotNone(self.apps.get_application("u1", 2027, "app-1"))
        self.assertIsNotNone(self.apps.get_application("u1", 2026, "old"))

    def test_withdrawal_rejects_accepted_and_rejected_applications(self):
        self.seed_application()
        for application_status in (ApplicationStatus.ACCEPTED, ApplicationStatus.REJECTED):
            with self.subTest(status=application_status):
                self.apps.update_application_status("u1", 2027, "app-1", application_status)
                response = self.client.delete("/application/app-1")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"], "application_not_in_progress")

    def test_withdrawal_rejects_each_type_of_round_activity(self):
        application = self.seed_application()
        rounds = RoundsRepository(self.db)
        # Include a later, unpublished draft round; checking only the active
        # round or public results would incorrectly permit withdrawal.
        rounds.create_round(Round(cycle=2027, number=2, status=RoundStatus.DRAFT,
                                  created_at=NOW, last_modified_at=NOW))
        clean_items = dict(self.db.items)
        for kind in ("attempt", "response", "result"):
            with self.subTest(kind=kind):
                self.db.items = dict(clean_items)
                if kind == "attempt":
                    AttemptsRepository(self.db).create_attempt(RoundAttempt(
                        cycle=2027, round_number=2, application_id=application.id,
                        question_ids=["q1"], started_at=NOW,
                        created_at=NOW, last_modified_at=NOW,
                    ))
                elif kind == "response":
                    ResponsesRepository(self.db, self.apps).create_response(Response(
                        id="q1", cycle=2027, round_number=2, application_id=application.id,
                        response="answer", created_at=NOW, last_modified_at=NOW,
                    ))
                else:
                    ResultsRepository(self.db).create_result(RoundResult(
                        cycle=2027, round_number=2, application_id=application.id,
                        score=5, status=ResultStatus.QUALIFIED,
                        created_at=NOW, last_modified_at=NOW,
                    ), "u1")
                before = dict(self.db.items)
                response = self.client.delete("/application/app-1")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["detail"], "application_has_activity")
                self.assertEqual(self.db.items, before)

    def test_withdrawal_does_not_use_other_applications_activity(self):
        self.seed_application()
        self.seed_application("other", "u2")
        RoundsRepository(self.db).create_round(Round(
            cycle=2027, number=1, created_at=NOW, last_modified_at=NOW,
        ))
        AttemptsRepository(self.db).create_attempt(RoundAttempt(
            cycle=2027, round_number=1, application_id="other", question_ids=[],
            started_at=NOW, created_at=NOW, last_modified_at=NOW,
        ))
        self.assertEqual(self.client.delete("/application/app-1").status_code, 204)
        self.assertIsNotNone(self.apps.get_application("u2", 2027, "other"))

    def test_concurrent_round_start_blocks_withdrawal(self):
        self.seed_application()
        delete = ApplicationsRepository.delete_unstarted_application

        def start_before_delete(repository, application):
            repository.mark_activity_started("u1", 2027, application.id)
            delete(repository, application)

        with patch.object(ApplicationsRepository, "delete_unstarted_application", start_before_delete):
            response = self.client.delete("/application/app-1")
        self.assertEqual(response.status_code, 409)
        self.assertIsNotNone(self.apps.get_application("u1", 2027, "app-1"))
        self.assertEqual(self.client.delete("/application/app-1").status_code, 409)

    def test_concurrent_status_change_blocks_withdrawal(self):
        self.seed_application()
        delete = ApplicationsRepository.delete_unstarted_application

        def accept_before_delete(repository, application):
            repository.update_application_status("u1", 2027, application.id, ApplicationStatus.ACCEPTED)
            delete(repository, application)

        with patch.object(ApplicationsRepository, "delete_unstarted_application", accept_before_delete):
            self.assertEqual(self.client.delete("/application/app-1").status_code, 409)
        self.assertEqual(self.apps.get_application("u1", 2027, "app-1").status, ApplicationStatus.ACCEPTED)

    def test_withdrawal_prevents_later_round_start_and_returns_database_errors(self):
        self.seed_application()
        with patch.object(ApplicationsRepository, "has_round_activity", side_effect=DatabaseError("offline")):
            response = self.client.delete("/application/app-1")
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()["detail"], "database_unavailable")
        self.assertEqual(self.client.delete("/application/app-1").status_code, 204)
        with self.assertRaises(ConditionFailedError):
            self.apps.mark_activity_started("u1", 2027, "app-1")

    def seed_round_question(self):
        RoundsRepository(self.db).create_round(Round(
            cycle=2027, number=1, status=RoundStatus.ACTIVE,
            created_at=NOW, last_modified_at=NOW,
        ))
        QuestionsRepository(self.db).create_question(Question(
            id="q1", cycle=2027, round_number=1, subdomain_code="WEB",
            type=QuestionType.SUBJECTIVE, question="Why web development?",
            created_at=NOW, last_modified_at=NOW,
        ))

    def test_start_attempt_endpoint_locks_withdrawal(self):
        self.seed_application()
        self.seed_round_question()
        response = self.client.post("/applications/app-1/rounds/1/attempt")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(self.db.items[("USER#u1", "CYCLE#2027#APPL#app-1")]["withdrawal_locked"])
        self.assertEqual(self.client.delete("/application/app-1").status_code, 409)

    def test_start_attempt_endpoint_cannot_write_after_concurrent_withdrawal(self):
        application = self.seed_application()
        self.seed_round_question()
        mark_started = ApplicationsRepository.mark_activity_started

        def withdraw_before_start(repository, user_id, cycle, application_id):
            repository.delete_unstarted_application(application)
            mark_started(repository, user_id, cycle, application_id)

        with patch.object(ApplicationsRepository, "mark_activity_started", withdraw_before_start):
            response = self.client.post("/applications/app-1/rounds/1/attempt")
        self.assertEqual(response.status_code, 404, response.text)
        self.assertIsNone(AttemptsRepository(self.db).get_attempt(2027, 1, "app-1"))


if __name__ == "__main__":
    unittest.main()
