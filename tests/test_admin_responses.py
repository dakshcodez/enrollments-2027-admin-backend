"""Review and retake tests crossing the student and admin HTTP APIs."""

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from app.db import ConditionFailedError, DatabaseError
from app.db.models import Admin, Response, RoundResult, ResultStatus, RoundStatus
from app.db.repository import AdminsRepository
from app.rounds.service import _select_questions
from test_dynamodb_integration import local_database
from test_round_endpoints import NOW, RoundFixture

LIST = "/admin/applications/responses/round/1"
RESET = "/admin/applications/app-1/responses/round/1"
ATTEMPT = "/applications/app-1/rounds/1/attempt"
RESPOND = "/applications/app-1/rounds/1/respond"


class QuizFixture(RoundFixture):
    def setUp(self):
        super().setUp()
        self.student = self.active_claims
        self.admin = replace(self.student, uid="staff", email="staff@vitstudent.ac.in")
        AdminsRepository(self.db).create_admin(Admin(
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

        self.assertEqual(self.client.put("/admin/flags", json={"published_rounds": [2]}).status_code, 200)
        reset = self.client.delete(RESET)
        self.assertEqual(reset.status_code, 204, reset.text)
        self.assertEqual(reset.content, b"")
        self.assertIsNone(self.attempts.get_attempt(2027, 1, "app-1"))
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
        self.results.create_result(RoundResult(
            cycle=2027, round_number=1, application_id="app-1", score=7,
            status=ResultStatus.QUALIFIED, created_at=NOW, last_modified_at=NOW,
        ), user_id="u1")
        result = "/applications/app-1/rounds/1/result"
        self.assertIsNone(self.client.get(result).json()["result"])
        self.active_claims = self.admin
        self.client.put("/admin/flags", json={"published_rounds": [1]})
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
        self.client.put("/admin/flags", json={"published_rounds": "1,2"})
        self.assertEqual(self.client.delete(RESET).json()["detail"], "round_published")
        self.client.put("/admin/flags", json={"published_rounds": []})
        self.results.create_result(RoundResult(
            cycle=2027, round_number=1, application_id="app-1", score=0,
            status=ResultStatus.QUALIFIED, created_at=NOW, last_modified_at=NOW,
        ), user_id="u1")
        self.assertEqual(self.client.delete(RESET).json()["detail"], "result_exists")
        self.assertIsNotNone(self.attempts.get_attempt(2027, 1, "app-1"))
        self.assertEqual(len(self.responses.get_responses_from_application(2027, 1, "app-1")), 2)

    def test_concurrent_publication_aborts_delete_and_preserves_answers(self):
        self.start_and_answer()
        write = self.db.transact_write

        def publish_first(actions):
            self.client.put("/admin/flags", json={"published_rounds": [1]})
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
