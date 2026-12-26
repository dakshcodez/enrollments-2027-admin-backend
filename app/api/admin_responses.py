"""Admin endpoints for reviewing answers and granting quiz retakes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, status

from app.admin import responses as service
from app.admin.errors import http_errors
from app.admin.pagination import CodeFilter, Identifier, Page, PageParams
from app.admin.responses import ApplicationAnswers, EvaluationDetail
from app.admin.results import post_result
from app.admin.schemas import AdminResultOut, ResultWrite
from app.auth.dependencies import get_current_admin, require_god
from app.db.models import Admin
from app.config import Settings
from app.db.repository import (
    ApplicationsRepository,
    AttemptsRepository,
    QuestionsRepository,
    ResponsesRepository,
    ResultsRepository,
    RoundsRepository,
    UsersRepository,
)
from app.dependencies import (
    get_applications_repository,
    get_attempts_repository,
    get_questions_repository,
    get_responses_repository,
    get_results_repository,
    get_rounds_repository,
    get_runtime_settings,
    get_users_repository,
)

router = APIRouter(
    prefix="/admin/applications",
    tags=["admin-responses"],
    dependencies=[Depends(get_current_admin)],
)

RoundNumber = Annotated[int, Path(ge=1, le=99)]


@router.get(
    "/responses/round/{round_id}",
    response_model=Page[ApplicationAnswers],
    summary="Review submissions by round, optionally for a single student",
)
def list_responses(
    round_id: RoundNumber,
    user_id: CodeFilter = None,
    subdomain: CodeFilter = None,
    scored: bool | None = None,
    params: PageParams = Depends(),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    users: UsersRepository = Depends(get_users_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    responses: ResponsesRepository = Depends(get_responses_repository),
    results: ResultsRepository = Depends(get_results_repository),
):
    """Each submission includes the current result and MCQ answer keys.

    Set scored=false for submissions still awaiting a score. Filtering precedes pagination.
    """
    with http_errors():
        return service.list_responses(
            settings.current_cycle, round_id, user_id, subdomain, scored, params,
            applications, rounds, users, questions, responses, results,
        )


@router.get(
    "/{application_id}/responses/round/{round_id}",
    response_model=EvaluationDetail,
    summary="Open an application's attempt, answers and saved score for one round",
)
def evaluation_detail(
    application_id: Identifier,
    round_id: RoundNumber,
    admin: Admin = Depends(get_current_admin),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    users: UsersRepository = Depends(get_users_repository),
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    responses: ResponsesRepository = Depends(get_responses_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> EvaluationDetail:
    """Return an empty response list for an application with no answers in this round."""
    with http_errors():
        detail = service.evaluation_detail(
            settings, application_id, round_id, applications, rounds, users,
            attempts, questions, responses, results,
        )
        if admin.role != "god" and (detail.result is not None or not detail.responses):
            detail.can_score = False
        return detail


@router.post(
    "/{application_id}/responses/round/{round_id}/score",
    response_model=AdminResultOut,
    summary="Record the first score for an evaluated submission",
)
def first_score(
    application_id: Identifier,
    round_id: RoundNumber,
    payload: ResultWrite,
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    users: UsersRepository = Depends(get_users_repository),
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    responses: ResponsesRepository = Depends(get_responses_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> AdminResultOut:
    """Never update a stored score. A zero is already a score."""
    with http_errors():
        return post_result(
            settings, round_id, application_id, payload, rounds, applications, results, users,
            attempts, questions, responses, initial_only=True,
        )


@router.delete(
    "/{application_id}/responses/round/{round_id}",
    dependencies=[Depends(require_god)],
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Clear an unpublished attempt without a manual score during active Round 1",
)
def reset_quiz(
    application_id: Identifier,
    round_id: RoundNumber,
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    results: ResultsRepository = Depends(get_results_repository),
    responses: ResponsesRepository = Depends(get_responses_repository),
) -> None:
    """Clear answers, timer, assignment and any automatic score for a fresh attempt."""
    with http_errors():
        service.reset_quiz(
            application_id, round_id, settings, applications, rounds, attempts, results, responses
        )
