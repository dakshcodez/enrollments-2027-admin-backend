from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path

from app.admin import results as service
from app.admin.errors import http_errors
from app.admin.schemas import AdminResultOut, CutoffRequest, CutoffResponse, ResultWrite
from app.auth.dependencies import get_current_admin
from app.config import Settings
from app.db.repository import (
    ApplicationsRepository,
    DomainsRepository,
    ResultsRepository,
    RoundsRepository,
    UsersRepository,
)
from app.dependencies import (
    get_runtime_settings,
    get_applications_repository,
    get_domains_repository,
    get_results_repository,
    get_rounds_repository,
    get_users_repository,
)

router = APIRouter(
    prefix="/admin/results",
    tags=["admin-results"],
    dependencies=[Depends(get_current_admin)],
)

RoundNumber = Annotated[int, Path(ge=1, le=99, description="Round number")]


@router.post(
    "/round/{round_id}/application/{application_id}",
    response_model=AdminResultOut,
    summary="Post an application's score",
)
async def post_result_endpoint(
    round_id: RoundNumber,
    application_id: str,
    payload: ResultWrite,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> AdminResultOut:
    """Record a score for a closed round, replacing any earlier one.

    The result is ``pending`` until a cutoff is applied, including when the
    score of an already decided result is corrected.

    Response Status:
        200: Score saved.
        404: ``round_not_found``, or ``application_not_found`` if the
            application does not exist or does not belong to ``user_id``.
        409: ``round_not_closed``.
    """
    with http_errors():
        return service.post_result(
            settings.current_cycle,
            round_id,
            application_id,
            payload,
            rounds,
            applications,
            results,
        )


@router.get(
    "/round/{round_id}/user/{user_id}",
    response_model=list[AdminResultOut],
    summary="Get a user's results in a round",
)
async def get_user_results_endpoint(
    round_id: RoundNumber,
    user_id: str,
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
) -> list[AdminResultOut]:
    """Return the round leaderboard, highest score first, or 404 ``round_not_found``."""
    with http_errors():
        return service.list_round_results(
            settings.current_cycle, round_id, rounds, applications, results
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
            settings.current_cycle,
            round_id,
            payload,
            rounds,
            domains,
            applications,
            results,
        )
