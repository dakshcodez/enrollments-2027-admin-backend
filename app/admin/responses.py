"""Review submitted answers and authorize a Round 1 retake."""

from collections import defaultdict

from app.admin.applications import ApplicationSummary, application_page, require_application
from app.admin.errors import AdminConflict, AdminResourceNotFound
from app.admin.pagination import PageParams
from app.admin.rounds import get_round
from app.admin.schemas import AdminQuestionOut
from app.config import Settings
from app.db import ConditionFailedError
from app.db.models import Response, RoundStatus
from app.db.repository import (
    ApplicationsRepository,
    AttemptsRepository,
    QuestionsRepository,
    ResponsesRepository,
    ResultsRepository,
    RoundsRepository,
    UsersRepository,
)


class ReviewedAnswer(Response):
    # Keep the submission visible if its question has since been removed.
    question: AdminQuestionOut | None


class ApplicationAnswers(ApplicationSummary):
    responses: list[ReviewedAnswer]


def list_responses(
    cycle: int,
    round_id: int,
    user_id: str | None,
    subdomain: str | None,
    params: PageParams,
    applications: ApplicationsRepository,
    rounds: RoundsRepository,
    users: UsersRepository,
    questions: QuestionsRepository,
    responses: ResponsesRepository,
) -> dict:
    """Paginate applications with submissions, keeping each answer set intact."""
    get_round(cycle, round_id, rounds)
    if user_id:
        records = applications.get_applications_from_user(user_id, cycle)
        if subdomain:
            records = [a for a in records if a.subdomain_code == subdomain]
        answers = [
            answer for record in records
            for answer in responses.get_responses_from_application(cycle, round_id, record.id)
        ]
    else:
        records = (
            applications.get_applications_by_domain(cycle, subdomain_code=subdomain)
            if subdomain else applications.get_applications_by_cycle(cycle)
        )
        answers = responses.get_round_responses(cycle, round_id) if records else []

    grouped: dict[str, list[Response]] = defaultdict(list)
    for answer in answers:
        grouped[answer.application_id].append(answer)
    submitted = [a for a in records if a.id in grouped]
    if len({a.id for a in submitted}) != len(submitted):
        raise AdminConflict("ambiguous_application_id")
    page = application_page(submitted, params, users, status=None)

    # Fetch the question pool only once per visible subdomain.
    pools = {
        code: {q.id: q for q in questions.get_questions_for_subdomain(cycle, round_id, code)}
        for code in {record.subdomain_code for record in page["items"]}
    }
    page["items"] = [
        ApplicationAnswers(
            **record.model_dump(),
            responses=[
                ReviewedAnswer(
                    **answer.model_dump(),
                    question=pools[record.subdomain_code].get(answer.id),
                )
                for answer in sorted(grouped[record.id], key=lambda r: (r.created_at, r.id))
            ],
        )
        for record in page["items"]
    ]
    return page


def reset_quiz(
    application_id: str,
    round_id: int,
    settings: Settings,
    applications: ApplicationsRepository,
    rounds: RoundsRepository,
    attempts: AttemptsRepository,
    results: ResultsRepository,
    responses: ResponsesRepository,
) -> None:
    cycle = settings.current_cycle
    if round_id != 1:
        raise AdminConflict("reset_only_allowed_in_round_1")
    require_application(cycle, application_id, applications)
    if get_round(cycle, round_id, rounds).status != RoundStatus.ACTIVE:
        raise AdminConflict("round_not_active")
    if round_id in settings.published_round_list:
        raise AdminConflict("round_published")
    if results.get_result(cycle, round_id, application_id) is not None:
        raise AdminConflict("result_exists")
    attempt = attempts.get_attempt(cycle, round_id, application_id)
    if attempt is None:
        raise AdminResourceNotFound("attempt_not_found")

    # Include every assigned key, even if an answer arrives during this read.
    question_ids = set(attempt.question_ids)
    question_ids.update(
        answer.id for answer in responses.get_responses_from_application(
            cycle, round_id, application_id, consistent_read=True
        )
    )
    # DynamoDB transactions allow 100 operations, four reserved for guards/attempt.
    if len(question_ids) > 96:
        raise AdminConflict("too_many_questions_for_atomic_reset")
    try:
        responses.reset_quiz(attempt, question_ids, settings.published_rounds)
    except ConditionFailedError as exc:
        raise AdminConflict("quiz_changed") from exc
