"""Exercise automatic MCQ marks through the student and admin routes."""

from unittest import TestCase
from unittest.mock import patch

from app.db import DatabaseError
from app.db.models import Domain, Question, Subdomain
from app.db.models.round_config import RoundQuestionConfig
from app.db.repository import DomainsRepository, ResultsRepository, RoundQuestionConfigRepository
from test_admin_responses import ATTEMPT, RESPOND, REVIEW, QuizFixture
from test_dynamodb_integration import local_database
from test_round_endpoints import NOW

ROUND = "/admin/round/1"
SCORE = "/admin/results/round/1/application/app-1"
CUTOFF = "/admin/results/round/1/apply-cutoff"
REGRADE = {"status": "closed", "grade_mcqs": True}


class McqScenarios(QuizFixture):
    def answer(self, key, value):
        response = self.client.post(RESPOND, json={"question_id": key, "response": value})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("correct", response.json())
        self.assertNotIn("mcq_score", response.json())

    def close_round(self):
        self.active_claims = self.admin
        closed = self.client.put(ROUND, json={"status": "closed"})
        self.assertEqual(closed.status_code, 200, closed.text)
        self.assertFalse(closed.json()["grading_in_progress"])

    def test_correct_wrong_skipped_and_idempotent_regrade(self):
        catalog = DomainsRepository(self.db)
        catalog.create_domain(Domain(code="TECH", name="Tech", created_at=NOW, last_modified_at=NOW))
        catalog.create_subdomain(Subdomain(
            domain_code="TECH", code="CC", name="Coding", created_at=NOW, last_modified_at=NOW,
        ))
        assigned = list(self.client.post(ATTEMPT).json()["questions"])
        for key, value in zip(assigned, ["a", "b", "a"]):
            self.answer(key, value)
        self.assertEqual(self.client.post(RESPOND, json={"question_id": assigned[0], "response": "a"}).status_code, 409)
        outside = next(f"q{i:03d}" for i in range(1, 16) if f"q{i:03d}" not in assigned)
        self.seed_response("app-1", outside)
        self.assertEqual(self.client.post("/applications/app-small/rounds/1/attempt").status_code, 200)
        self.active_claims = self.admin
        current = self.client.get(REVIEW).json()
        self.assertEqual(current["result"]["mcq_score"], 2)
        self.assertEqual(current["mcq_grade"], {"earned": 2, "possible": 10, "written_questions": 0})
        self.assertEqual(self.client.put(ROUND, json=REGRADE).status_code, 409)
        self.close_round()
        saved = self.client.get(REVIEW).json()["result"]
        self.assertEqual((saved["score"], saved["mcq_score"], saved["status"]), (2, 2, "pending"))
        skipped = self.results.get_result(2027, 1, "app-small")
        self.assertEqual((skipped.score, skipped.mcq_score), (0, 0))
        cutoff = self.client.post(CUTOFF, json={"subdomain": "CC", "cutoff": 2})
        self.assertEqual(cutoff.status_code, 200, cutoff.text)
        self.assertEqual(self.client.put(ROUND, json=REGRADE).status_code, 200)
        self.assertEqual(self.client.get(REVIEW).json()["result"]["status"], "qualified")
        self.assertEqual(self.client.post(SCORE, json={"user_id": "u1", "score": 0}).status_code, 200)
        self.assertEqual(self.client.put(ROUND, json=REGRADE).status_code, 200)
        override = self.client.get(REVIEW).json()["result"]
        self.assertEqual(override["score"], 0)
        self.assertIsNone(override["mcq_score"])

    def test_mixed_quiz_adds_mcqs_once_to_written_marks(self):
        self.questions.create_question(Question(
            cycle=2027, round_number=1, subdomain_code="CC", id="essay", type="subjective",
            question="Explain the solution.", created_at=NOW, last_modified_at=NOW,
        ))
        RoundQuestionConfigRepository(self.db).create_config(RoundQuestionConfig(
            cycle=2027, round_number=1, subdomain_code="CC", mcq_count=2, subjective_count=1,
            created_at=NOW, last_modified_at=NOW,
        ))
        for key in self.client.post(ATTEMPT).json()["questions"]:
            self.answer(key, "Written answer" if key == "essay" else "a")
        self.close_round()
        current = self.client.get(REVIEW).json()
        self.assertEqual(current["mcq_grade"], {"earned": 2, "possible": 2, "written_questions": 1})
        self.assertIsNone(current["result"])
        payload = {"user_id": "u1", "written_score": 3.5}
        for invalid in ({"score": 1}, {"written_score": -1}, {"written_score": 9999}):
            self.assertEqual(self.client.post(SCORE, json={**payload, **invalid}).status_code, 422)
        for _ in range(2):
            saved = self.client.post(SCORE, json=payload)
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["score"], 5.5)
        self.assertEqual(self.client.put(ROUND, json=REGRADE).status_code, 200)
        review = self.client.get(REVIEW).json()["result"]
        self.assertEqual((review["mcq_score"], review["written_score"], review["score"]), (2, 3.5, 5.5))
        # A corrected answer key changes only the automatically calculated portion.
        assignment = self.attempts.get_attempt(2027, 1, "app-1")
        key = next(key for key in assignment.question_ids if key != "essay")
        question = self.questions.get_question(2027, 1, "CC", key)
        question.correct = "b"
        self.questions.update_question(question)
        self.assertEqual(self.client.put(ROUND, json=REGRADE).status_code, 200)
        updated = self.client.get(REVIEW).json()["result"]
        self.assertEqual((updated["mcq_score"], updated["written_score"], updated["score"]), (1, 3.5, 4.5))


class McqTests(McqScenarios, TestCase):
    def test_incomplete_grading_can_retry_and_cannot_publish(self):
        self.start_and_answer()
        with patch.object(ResultsRepository, "save_grades", side_effect=DatabaseError("offline")):
            self.assertEqual(self.client.put(ROUND, json={"status": "closed"}).status_code, 503)
        self.assertTrue(self.client.get(ROUND).json()["grading_in_progress"])
        for response in [
            self.client.put("/admin/flags", json={"published_rounds": [1]}),
            self.client.post(SCORE, json={"user_id": "u1", "score": 1}),
            self.client.put(ROUND, json={"status": "active"}),
        ]:
            self.assertEqual(response.json()["detail"], "grading_in_progress")
        self.close_round()
        self.assertEqual(self.client.get(REVIEW).json()["result"]["mcq_score"], 0)

    def test_close_racing_a_submission_cannot_miss_an_accepted_answer(self):
        key = next(iter(self.client.post(ATTEMPT).json()["questions"]))
        write = self.db.transact_write

        def close_before_write(actions):
            with patch.object(self.db, "transact_write", side_effect=write):
                self.close_round()
            write(actions)

        with patch.object(self.db, "transact_write", side_effect=close_before_write):
            late = self.client.post(RESPOND, json={"question_id": key, "response": "a"})
        self.assertEqual(late.status_code, 409)
        self.assertEqual(late.json()["detail"], "round_changed")
        self.assertIsNone(self.responses.get_response(2027, 1, "app-1", key))
        self.assertEqual(self.results.get_result(2027, 1, "app-1").score, 0)


class DynamoMcqTests(McqScenarios, TestCase):
    def create_database(self):
        return self.enterContext(local_database())
