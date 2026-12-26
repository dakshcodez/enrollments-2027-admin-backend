"""Service-level checks for evaluating answers during an active round."""

from datetime import datetime, timezone
from unittest import TestCase

from app.admin.results import post_result, review_blocker
from app.admin.schemas import ResultWrite
from app.db.models import Question, RoundAttempt, RoundResult, RoundStatus
from app.rounds.schemas import RespondRequest
from app.rounds.service import submit_response, update_response
from test_round_endpoints import NOW, RoundFixture


class LiveEvaluationTests(RoundFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.user = self.users.get_user("u1")
        self.addCleanup(self.client.close)

    def assign(self, ids):
        now = datetime.now(timezone.utc)
        self.attempts.create_attempt(RoundAttempt(
            cycle=2027, round_number=1, application_id="app-1", question_ids=ids,
            started_at=now, created_at=now, last_modified_at=now,
        ))

    def answer(self, key, value):
        return submit_response(
            self.user, "app-1", 1, RespondRequest(question_id=key, response=value),
            self.settings, self.apps, self.rounds, self.questions, self.attempts,
            self.responses, self.results,
        )

    def test_mcqs_are_scored_after_each_answer(self):
        self.assign(["q001", "q002"])
        self.answer("q001", "a")
        self.assertEqual(self.results.get_result(2027, 1, "app-1").score, 1)
        self.answer("q002", "b")
        result = self.results.get_result(2027, 1, "app-1")
        self.assertEqual((result.score, result.mcq_score), (1, 1))

    def test_new_answer_clears_written_score_and_keeps_mcq_marks_visible(self):
        self.questions.create_question(Question(
            cycle=2027, round_number=1, subdomain_code="CC", id="essay", type="subjective",
            question="Explain", created_at=NOW, last_modified_at=NOW,
        ))
        self.assign(["q001", "essay"])
        self.answer("q001", "a")
        self.assertIsNone(self.results.get_result(2027, 1, "app-1"))
        post_result(self.settings, 1, "app-1", ResultWrite(user_id="u1", written_score=4),
                    self.rounds, self.apps, self.results, self.users, self.attempts,
                    self.questions, self.responses, initial_only=True)
        self.assertEqual(self.results.get_result(2027, 1, "app-1").score, 5)
        self.answer("essay", "My answer")
        self.assertIsNone(self.results.get_result(2027, 1, "app-1"))
        from app.admin.responses import evaluation_detail
        detail = evaluation_detail(self.settings, "app-1", 1, self.apps, self.rounds,
                                   self.users, self.attempts, self.questions, self.responses, self.results)
        self.assertEqual(detail.mcq_grade.earned, 1)
        self.assertTrue(detail.can_score)

    def test_draft_is_not_reviewable(self):
        record = self.rounds.get_round(2027, 1)
        self.assertIsNone(review_blocker(self.settings, record))
        record.status = RoundStatus.DRAFT
        self.assertEqual(review_blocker(self.settings, record), "round_not_closed")

    def test_editing_round_two_answer_returns_it_to_unscored(self):
        first = self.rounds.get_round(2027, 1)
        first.status = RoundStatus.CLOSED
        self.rounds.update_round(first)
        second = self.rounds.get_round(2027, 2)
        second.status = RoundStatus.ACTIVE
        self.rounds.update_round(second)
        self.settings.published_rounds = "1"
        self.results.create_result(RoundResult(
            cycle=2027, round_number=1, application_id="app-1", score=1,
            status="qualified", created_at=NOW, last_modified_at=NOW,
        ), "u1")
        args = (self.user, "app-1", 2)
        repositories = (self.settings, self.apps, self.rounds, self.questions,
                        self.attempts, self.responses, self.results)
        submit_response(*args, RespondRequest(question_id="proj-1", response="First"), *repositories)
        post_result(self.settings, 2, "app-1", ResultWrite(user_id="u1", score=4),
                    self.rounds, self.apps, self.results, self.users, self.attempts,
                    self.questions, self.responses, initial_only=True)
        update_response(*args, RespondRequest(question_id="proj-1", response="First"), *repositories)
        self.assertEqual(self.results.get_result(2027, 2, "app-1").score, 4)
        update_response(*args, RespondRequest(question_id="proj-1", response="Updated"), *repositories)
        self.assertIsNone(self.results.get_result(2027, 2, "app-1"))
        from app.admin.pagination import PageParams
        from app.admin.responses import list_responses
        queue = list_responses(2027, 2, None, None, False, PageParams(), self.apps, self.rounds,
                               self.users, self.questions, self.responses, self.results)
        self.assertEqual([item.id for item in queue["items"]], ["app-1"])
