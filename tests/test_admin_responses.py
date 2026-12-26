"""Review and retake tests crossing the student and admin HTTP APIs."""

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.db import ConditionFailedError, DatabaseError
from app.db.models import (
    Admin, Application, Domain, Response, RoundResult, ResultStatus, RoundStatus, Subdomain,
)
from app.db.repository import AdminsRepository, DomainsRepository, ResponsesRepository
from app.rounds.service import _select_questions
from test_dynamodb_integration import local_database
from test_round_endpoints import NOW, RoundFixture

LIST = "/admin/applications/responses/round/1"
REVIEW = "/admin/applications/app-1/responses/round/1"
RESET = REVIEW
ATTEMPT = "/applications/app-1/rounds/1/attempt"
RESPOND = "/applications/app-1/rounds/1/respond"


class QuizFixture(RoundFixture):
    def setUp(self):
        super().setUp()
        self.student = self.active_claims
        self.admin = replace(self.student, uid="staff", email="staff@vitstudent.ac.in")
        AdminsRepository(self.db).create_admin(Admin(
            role="god",
            id="staff", name="Admin", email=self.admin.email,
            created_at=NOW, last_modified_at=NOW,
        ))
        self.addCleanup(self.client.close)

    def start_and_answer(self):
        self.active_claims = self.student
        start = self.client.post(ATTEMPT)
        self.assertEqual(start.status_code, 200, start.text)
        body = start.json()
        for question in list(body["questions"])[:2]:
            answer = self.client.post(RESPOND, json={"question_id": question, "response": "b"})
            self.assertEqual(answer.status_code, 200, answer.text)
        self.active_claims = self.admin
        return body

    def seed_response(self, app_id, question, *, cycle=2027, number=1):
        return self.responses.create_response(Response(
            id=question, application_id=app_id, cycle=cycle, round_number=number,
            response="a", created_at=NOW, last_modified_at=NOW,
        ))

    def check_evaluation(self):
        stamps = {"created_at": NOW, "last_modified_at": NOW}
        domains = DomainsRepository(self.db)
        domains.create_domain(Domain(code="TECH", name="Technical", **stamps))
        domains.create_subdomain(Subdomain(domain_code="TECH", code="CC", name="Coding", **stamps))
        attempt = self.start_and_answer()
        self.seed_response("app-small", "wq001")
        self.seed_response("app-other", "q001")
        self.seed_response("app-1", "proj-1", number=2)
        self.seed_response("app-1", "old", cycle=2026)

        # Opening one application must not scan every answer or load a sibling's answers.
        with patch.object(self.db, "scan", side_effect=AssertionError("Unexpected scan")):
            opened = self.client.get(REVIEW)
        self.assertEqual(opened.status_code, 200, opened.text)
        detail = opened.json()
        self.assertEqual((detail["id"], detail["user"]["name"]), ("app-1", "Student One"))
        self.assertNotIn("firebase_uid", detail["user"])
        self.assertEqual(detail["attempt"]["question_ids"], list(attempt["questions"]))
        self.assertEqual({a["id"] for a in detail["responses"]}, set(list(attempt["questions"])[:2]))
        self.assertTrue(all(a["question"]["correct"] == "a" for a in detail["responses"]))
        self.assertEqual(detail["result"]["mcq_score"], 0)
        self.assertTrue(detail["can_score"])
        self.assertFalse(detail["published"])
        self.assertEqual(detail["round_status"], "active")
        self.assertEqual(self.client.get(LIST + "?scored=false").json()["total"], 2)
        self.assertEqual(self.client.get(LIST + "?scored=true").json()["total"], 1)

        closed = self.client.put("/admin/round/1", json={"status": "closed"})
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertTrue(self.client.get(REVIEW).json()["can_score"])
        saved = self.client.post(
            "/admin/results/round/1/application/app-1", json={"user_id": "u1", "score": 0}
        )
        self.assertEqual(saved.status_code, 200, saved.text)
        scored, = self.client.get(LIST + "?scored=true").json()["items"]
        self.assertEqual(scored["id"], "app-1")
        self.assertEqual(scored["result"]["score"], 0)
        self.assertEqual(scored["result"]["status"], "pending")
        self.assertEqual(self.client.get(REVIEW).json()["result"], scored["result"])
        unscored = self.client.get(LIST + "?scored=false&page_size=1&page=2").json()
        self.assertEqual((unscored["total"], unscored["items"][0]["id"]), (2, "app-small"))
        sibling, = self.client.get(LIST + "?user_id=u1&scored=false").json()["items"]
        self.assertEqual(sibling["id"], "app-small")
        self.assertIsNone(sibling["result"])
        self.assertEqual(sibling["responses"][0]["question"]["correct"], "b")

        cutoff = self.client.post(
            "/admin/results/round/1/apply-cutoff", json={"subdomain": "CC", "cutoff": 0}
        )
        self.assertEqual(cutoff.status_code, 200, cutoff.text)
        published = self.client.put("/admin/flags", json={"published_rounds": [1]})
        self.assertEqual(published.status_code, 200, published.text)
        final = self.client.get(REVIEW).json()
        self.assertTrue(final["published"])
        self.assertFalse(final["can_score"])
        self.assertEqual(final["result"]["status"], "qualified")
        self.assertEqual(final["result"]["cutoff"], 0)
        self.assertEqual(final["status"], "in_progress")

    def check_retake(self):
        first = self.start_and_answer()
        initial = self.attempts.get_attempt(2027, 1, "app-1")
        answers = self.responses.get_responses_from_application(2027, 1, "app-1")
        other = self.seed_response("app-other", "q001")
        r2 = self.seed_response("app-1", "proj-1", number=2)
        prior = self.seed_response("app-1", "q001", cycle=2026)

        review = self.client.get(LIST, params={"user_id": "u1"})
        self.assertEqual(review.status_code, 200, review.text)
        group, = review.json()["items"]
        self.assertEqual(group["user"]["reg_no"], "25BCE2349")
        self.assertNotIn("firebase_uid", group["user"])
        self.assertEqual(len(group["responses"]), 2)
        for answer in group["responses"]:
            self.assertEqual(answer["response"], "b")
            self.assertEqual(answer["question"]["correct"], "a")
            self.assertEqual(answer["question"]["id"], answer["id"])
            self.assertIn(answer["id"], first["questions"])

        self.assertEqual(self.client.put("/admin/flags", json={"quiz_grace_seconds": 20}).status_code, 200)
        reset = self.client.delete(RESET)
        self.assertEqual(reset.status_code, 204, reset.text)
        self.assertEqual(reset.content, b"")
        self.assertIsNone(self.attempts.get_attempt(2027, 1, "app-1"))
        fresh = self.client.get(REVIEW).json()
        self.assertIsNone(fresh["attempt"])
        self.assertEqual(fresh["responses"], [])
        self.assertEqual(self.responses.get_responses_from_application(2027, 1, "app-1"), [])
        self.assertIsNotNone(self.apps.get_application("u1", 2027, "app-1"))
        self.assertEqual(self.responses.get_response(2027, 1, "app-other", "q001"), other)
        self.assertEqual(self.responses.get_response(2027, 2, "app-1", "proj-1"), r2)
        self.assertEqual(self.responses.get_response(2026, 1, "app-1", "q001"), prior)
        self.assertEqual([a["id"] for a in self.client.get(LIST).json()["items"]], ["app-other"])
        self.assertEqual(self.client.delete(RESET).status_code, 404)

        self.active_claims = self.student
        payload = {"question_id": answers[0].id, "response": "a"}
        self.assertEqual(self.client.post(RESPOND, json=payload).status_code, 403)
        with patch("app.rounds.service._select_questions", wraps=_select_questions) as draw:
            next_attempt = self.client.post(ATTEMPT)
            draw.assert_called_once()
        self.assertEqual(next_attempt.status_code, 200, next_attempt.text)
        second = next_attempt.json()
        self.assertNotEqual(first["started_at"], second["started_at"])
        self.assertNotEqual(first["expires_at"], second["expires_at"])
        self.assertEqual(len(second["questions"]), 10)
        # A write that was validated against the OLD attempt must still fail.
        with self.assertRaises(ConditionFailedError):
            self.responses.create_response(answers[0], attempt_started_at=initial.started_at)
        payload["question_id"] = next(iter(second["questions"]))
        self.assertEqual(self.client.post(RESPOND, json=payload).status_code, 200)
        self.assertEqual(self.client.post(RESPOND, json=payload).status_code, 409)


class ResponseReviewTests(QuizFixture, unittest.TestCase):
    def test_individual_evaluation_and_scored_queue(self):
        self.check_evaluation()

    def test_evaluation_empty_answer_set_and_error_handling(self):
        self.assertEqual(self.client.get(REVIEW).status_code, 403)
        self.active_claims = self.admin
        empty = self.client.get(REVIEW).json()
        self.assertIsNone(empty["attempt"])
        self.assertEqual(empty["responses"], [])
        self.assertIsNone(empty["result"])
        for path, error in (
            (REVIEW.replace("app-1", "missing"), "application_not_found"),
            (REVIEW[:-1] + "7", "round_not_found"),
        ):
            failure = self.client.get(path)
            self.assertEqual((failure.status_code, failure.json()["detail"]), (404, error))
        for bad in (REVIEW[:-1] + "0", REVIEW.replace("app-1", "%20"), LIST + "?scored=unknown"):
            self.assertEqual(self.client.get(bad).status_code, 422)
        with patch.object(
            ResponsesRepository, "get_responses_from_application", side_effect=DatabaseError("private")
        ):
            failure = self.client.get(REVIEW)
        self.assertEqual(failure.status_code, 503)
        self.assertEqual(failure.json(), {"detail": "database_unavailable"})

    def test_ambiguous_owners_cannot_be_hidden_by_filters(self):
        self.start_and_answer()
        self.apps.create_application(Application(
            id="app-1", user_id="u2", cycle=2027, domain_code="TECH", subdomain_code="WEB",
            created_at=NOW, last_modified_at=NOW,
        ))
        for path in (REVIEW, LIST, LIST + "?user_id=u1", LIST + "?subdomain=CC"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json(), {"detail": "ambiguous_application_id"})

    def test_queue_reads_answer_content_only_for_the_requested_page(self):
        self.start_and_answer()
        self.seed_response("app-other", "q001")
        with patch.object(self.db, "scan", wraps=self.db.scan) as scan, patch.object(
            ResponsesRepository, "get_response_page", wraps=self.responses.get_response_page
        ) as read:
            page = self.client.get(LIST + "?page=2&page_size=1")
        self.assertEqual(page.status_code, 200, page.text)
        self.assertEqual(scan.call_args.kwargs["projection"], ("PK", "SK"))
        read.assert_called_once_with(2027, 1, {"app-other": ["q001"]})
        self.assertEqual(page.json()["items"][0]["responses"][0]["application_id"], "app-other")

    def test_review_reset_and_retake(self):
        self.check_retake()

    def test_live_flags_change_grace_period_and_result_visibility(self):
        first = self.start_and_answer()
        self.db.update_item("CYCLE#2027#ROUND#01#APPL#app-1", "ATTEMPT", {
            "expires_at": datetime.now(timezone.utc) - timedelta(seconds=60),
        })
        payload = {"question_id": list(first["questions"])[2], "response": "a"}
        self.active_claims = self.student
        expired = self.client.post(RESPOND, json=payload)
        self.assertEqual(expired.json()["detail"], "attempt_expired")
        self.active_claims = self.admin
        self.client.put("/admin/flags", json={"quiz_grace_seconds": 120})
        self.active_claims = self.student
        self.assertEqual(self.client.post(RESPOND, json=payload).status_code, 200)
        self.results.update_result(RoundResult(
            cycle=2027, round_number=1, application_id="app-1", score=7,
            status=ResultStatus.QUALIFIED, created_at=NOW, last_modified_at=NOW,
        ), user_id="u1")
        result = "/applications/app-1/rounds/1/result"
        self.assertIsNone(self.client.get(result).json()["result"])
        self.active_claims = self.admin
        closed = self.client.put("/admin/round/1", json={"status": "closed"})
        self.assertEqual(closed.status_code, 200, closed.text)
        published = self.client.put("/admin/flags", json={"published_rounds": [1]})
        self.assertEqual(published.status_code, 200, published.text)
        self.active_claims = self.student
        self.assertEqual(self.client.get(result).json()["result"]["score"], 7)

    def test_oversized_reset_is_rejected_without_partial_deletion(self):
        self.start_and_answer()
        self.db.update_item("CYCLE#2027#ROUND#01#APPL#app-1", "ATTEMPT", {
            "question_ids": [f"q{i:03d}" for i in range(1, 98)],
        })
        response = self.client.delete(RESET)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "too_many_questions_for_atomic_reset")
        self.assertIsNotNone(self.attempts.get_attempt(2027, 1, "app-1"))
        self.assertEqual(len(self.responses.get_responses_from_application(2027, 1, "app-1")), 2)

    def test_search_filters_pagination_and_round_scope(self):
        self.start_and_answer()
        self.seed_response("app-other", "q004")
        self.seed_response("app-small", "wq001")
        self.seed_response("app-small", "unknown")
        self.seed_response("app-1", "proj-1", number=2)
        self.seed_response("app-1", "old", cycle=2026)
        for query, ids in (
            ("", ["app-1", "app-other", "app-small"]),
            ("?user_id=u1", ["app-1", "app-small"]),
            ("?subdomain=CC", ["app-1", "app-other"]),
            ("?user_id=u1&subdomain=WEB", ["app-small"]),
            ("?q=STUDENT%20two", ["app-other"]),
            ("?q=25bce2349&subdomain=CC", ["app-1"]),
            ("?user_id=u2&subdomain=WEB", []),
        ):
            with self.subTest(query=query):
                response = self.client.get(LIST + query)
                self.assertEqual(response.status_code, 200, response.text)
                page = response.json()
                self.assertEqual(page["total"], len(ids))
                self.assertEqual([a["id"] for a in page["items"]], ids)
                for group in page["items"]:
                    for answer in group["responses"]:
                        self.assertEqual((answer["cycle"], answer["round_number"]), (2027, 1))
                        if answer["id"] == "unknown":
                            self.assertIsNone(answer["question"])
        page = self.client.get(LIST + "?page_size=1&page=2").json()
        self.assertEqual((page["total_pages"], page["total"]), (3, 3))
        self.assertEqual([a["id"] for a in page["items"]], ["app-other"])
        self.assertEqual(self.client.get(LIST + "?page=4&page_size=1").json()["items"], [])
        for bad in ("?page=0", "?page_size=101", "?user_id=", "?subdomain=%20"):
            self.assertEqual(self.client.get(LIST + bad).status_code, 422)

    def test_non_admin_access_denied_and_missing_records(self):
        self.assertEqual(self.client.get(LIST).status_code, 403)
        self.assertEqual(self.client.delete(RESET).status_code, 403)
        self.active_claims = self.admin
        self.assertEqual(self.client.get(LIST).json()["items"], [])
        self.assertEqual(self.client.get(LIST[:-1] + "0").status_code, 422)
        self.assertEqual(self.client.get(LIST[:-1] + "3").status_code, 404)
        self.assertEqual(self.client.delete(RESET.replace("app-1", "missing")).status_code, 404)
        self.assertEqual(self.client.delete(RESET).json()["detail"], "attempt_not_found")

    def test_only_active_unscored_unpublished_round_one(self):
        self.start_and_answer()
        self.assertEqual(self.client.delete(RESET[:-1] + "2").status_code, 409)
        record = self.rounds.get_round(2027, 1)
        for state in (RoundStatus.CLOSED, RoundStatus.DRAFT):
            record.status = state
            self.rounds.update_round(record)
            self.assertEqual(self.client.delete(RESET).json()["detail"], "round_not_active")
        record.status = RoundStatus.ACTIVE
        self.rounds.update_round(record)
        # An old deployment may have published an active round. Keep the reset guard.
        self.settings.published_rounds = "1,2"
        self.assertEqual(self.client.delete(RESET).json()["detail"], "round_published")
        self.settings.published_rounds = ""
        self.results.update_result(RoundResult(
            cycle=2027, round_number=1, application_id="app-1", score=0,
            status=ResultStatus.QUALIFIED, created_at=NOW, last_modified_at=NOW,
        ), user_id="u1")
        self.assertEqual(self.client.delete(RESET).json()["detail"], "result_exists")
        self.assertIsNotNone(self.attempts.get_attempt(2027, 1, "app-1"))
        self.assertEqual(len(self.responses.get_responses_from_application(2027, 1, "app-1")), 2)

    def test_concurrent_publication_aborts_delete_and_preserves_answers(self):
        self.start_and_answer()
        self.assertEqual(self.client.put("/admin/flags", json={"quiz_grace_seconds": 20}).status_code, 200)
        write = self.db.transact_write

        def publish_first(actions):
            # Simulate a legacy writer changing the stored flags during reset.
            self.db.update_item("APP_FLAGS", "SELF", {"published_rounds": "1"})
            return write(actions)

        with patch.object(self.db, "transact_write", side_effect=publish_first):
            response = self.client.delete(RESET)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"], "quiz_changed")
        self.assertIsNotNone(self.attempts.get_attempt(2027, 1, "app-1"))
        self.assertEqual(len(self.responses.get_responses_from_application(2027, 1, "app-1")), 2)

    def test_reset_without_any_submissions_and_graceful_database_failure(self):
        self.assertEqual(self.client.post(ATTEMPT).status_code, 200)
        self.active_claims = self.admin
        with patch.object(self.db, "transact_write", side_effect=DatabaseError("private")):
            response = self.client.delete(RESET)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "database_unavailable")
        self.assertEqual(self.client.delete(RESET).status_code, 204)


class DynamoQuizTests(QuizFixture, unittest.TestCase):
    def create_database(self):
        return self.enterContext(local_database())

    def test_quiz_round_trip_dynamodb_local(self):
        self.check_retake()

    def test_evaluation_round_trip_dynamodb_local(self):
        self.check_evaluation()
