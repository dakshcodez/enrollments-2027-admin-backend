from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path

from app.admin import results as service
from app.admin.errors import http_errors
from app.admin.pagination import Identifier
from app.admin.schemas import AdminResultOut, CutoffRequest, CutoffResponse, ResultWrite
from app.auth.dependencies import read_or_god
from app.config import Settings
from app.db.repository import (
    ApplicationsRepository,
    AttemptsRepository,
    QuestionsRepository,
    ResponsesRepository,
    DomainsRepository,
    ResultsRepository,
    RoundsRepository,
    UsersRepository,
)
from app.dependencies import (
    get_runtime_settings,
    get_applications_repository,
    get_attempts_repository,
    get_questions_repository,
    get_responses_repository,
    get_domains_repository,
    get_results_repository,
    get_rounds_repository,
    get_users_repository,
)

router = APIRouter(
    prefix="/admin/results",
    tags=["admin-results"],
    dependencies=[Depends(read_or_god)],
)

RoundNumber = Annotated[int, Path(ge=1, le=99, description="Round number")]


@router.post(
    "/round/{round_id}/application/{application_id}",
    response_model=AdminResultOut,
    summary="Post an application's score",
)
async def post_result_endpoint(
    round_id: RoundNumber,
    application_id: Identifier,
    payload: ResultWrite,
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    responses: ResponsesRepository = Depends(get_responses_repository),
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    results: ResultsRepository = Depends(get_results_repository),
    users: UsersRepository = Depends(get_users_repository),
) -> AdminResultOut:
    """Record a score for an active or closed round, replacing any earlier one.

    Send written_score for a mixed attempt. The server adds MCQ marks.
    An explicit score is a manual total. Changed totals remain pending until a cutoff.
    Resubmitting an unchanged score preserves the current decision and cutoff.

    Response Status:
        200: Score saved.
        404: ``round_not_found``, or ``application_not_found`` if the
            application does not exist or does not belong to ``user_id``.
        409: ``round_not_closed``.
    """
    with http_errors():
        return service.post_result(
            settings,
            round_id,
            application_id,
            payload,
            rounds,
            applications,
            results,
            users,
            attempts,
            questions,
            responses,
        )


@router.get(
    "/round/{round_id}/user/{user_id}",
    response_model=list[AdminResultOut],
    summary="Get a user's results in a round",
)
async def get_user_results_endpoint(
    round_id: RoundNumber,
    user_id: Identifier,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    users: UsersRepository = Depends(get_users_repository),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> list[AdminResultOut]:
    """Return one result per scored application, as users may apply to several subdomains.

    Response Status:
        200: Results returned; empty if nothing has been scored yet.
        404: ``round_not_found`` or ``user_not_found``.
    """
    with http_errors():
        return service.get_user_round_results(
            settings.current_cycle,
            round_id,
            user_id,
            rounds,
            users,
            applications,
            results,
        )


@router.get(
    "/round/{round_id}",
    response_model=list[AdminResultOut],
    summary="List a round's results by score",
)
async def list_results_endpoint(
    round_id: RoundNumber,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    results: ResultsRepository = Depends(get_results_repository),
    users: UsersRepository = Depends(get_users_repository),
) -> list[AdminResultOut]:
    """Return the round leaderboard, highest score first, or 404 ``round_not_found``."""
    with http_errors():
        return service.list_round_results(
            settings.current_cycle, round_id, rounds, applications, results, users
        )


@router.post(
    "/round/{round_id}/apply-cutoff",
    response_model=CutoffResponse,
    summary="Qualify or disqualify a subdomain by score",
)
async def apply_cutoff_endpoint(
    round_id: RoundNumber,
    payload: CutoffRequest,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    domains: DomainsRepository = Depends(get_domains_repository),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> CutoffResponse:
    """Qualify scores at or above the cutoff and disqualify the rest.

    Response Status:
        200: Cutoff applied; the body reports how many results got each status.
        404: ``round_not_found`` or ``subdomain_not_found``.
        409: ``round_not_closed``.
    """
    with http_errors():
        return service.apply_cutoff(
            settings,
            round_id,
            payload,
            rounds,
            domains,
            applications,
            results,
        )
