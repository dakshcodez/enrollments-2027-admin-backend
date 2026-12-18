"""Admin endpoints for reviewing answers and granting quiz retakes."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status

from app.admin import responses as service
from app.admin.errors import http_errors
from app.admin.pagination import Page, PageParams
from app.admin.responses import ApplicationAnswers
from app.auth.dependencies import get_current_admin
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
Filter = Annotated[str | None, Query(pattern=r"^[^\s#](?:[^#]*[^\s#])?$")]


@router.get(
    "/responses/round/{round_id}",
    response_model=Page[ApplicationAnswers],
    summary="Review submissions by round, optionally for a single student",
)
def list_responses(
    round_id: RoundNumber,
    user_id: Filter = None,
    subdomain: Filter = None,
    params: PageParams = Depends(),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    users: UsersRepository = Depends(get_users_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    responses: ResponsesRepository = Depends(get_responses_repository),
):
    """Each item is an application with answers. The MCQ answer key is in question.correct."""
    with http_errors():
        return service.list_responses(
            settings.current_cycle, round_id, user_id, subdomain, params,
            applications, rounds, users, questions, responses,
        )


@router.delete(
    "/{application_id}/responses/round/{round_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Clear an unscored, unpublished attempt during active Round 1",
)
def reset_quiz(
    application_id: Annotated[str, Path(pattern=r"^[^\s#](?:[^#]*[^\s#])?$")],
    round_id: RoundNumber,
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    results: ResultsRepository = Depends(get_results_repository),
    responses: ResponsesRepository = Depends(get_responses_repository),
) -> None:
    """Clear answers, timer and assignment. The student starts a fresh attempt on demand."""
    with http_errors():
        service.reset_quiz(
            application_id, round_id, settings, applications, rounds, attempts, results, responses
        )
