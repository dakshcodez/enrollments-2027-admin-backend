from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, status

from app.admin import rounds as service
from app.admin.errors import http_errors
from app.admin.schemas import RoundOut, RoundUpdate
from app.auth.dependencies import get_current_admin
from app.config import Settings
from app.db.models import Round
from app.db.repository import DomainsRepository, QuestionsRepository, RoundsRepository
from app.dependencies import (
    get_runtime_settings,
    get_domains_repository,
    get_questions_repository,
    get_rounds_repository,
)

router = APIRouter(
    prefix="/admin",
    tags=["admin-rounds"],
    dependencies=[Depends(get_current_admin)],
)

RoundNumber = Annotated[int, Path(ge=1, le=99, description="Round number")]


@router.get("/rounds", response_model=list[RoundOut], summary="List rounds")
async def list_rounds_endpoint(
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
) -> list[Round]:
    """Return every round of the current cycle with its status."""
    return rounds.get_rounds(settings.current_cycle)


@router.post(
    "/round/{id}",
    response_model=RoundOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a round",
)
async def create_round_endpoint(
    id: RoundNumber,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
) -> Round:
    """Create a draft round in the current cycle.

    Response Status:
        201: Round created.
        409: ``round_already_exists``.
    """
    with http_errors():
        return service.create_round(settings.current_cycle, id, rounds)


@router.get("/round/{id}", response_model=RoundOut, summary="Get a round")
async def get_round_endpoint(
    id: RoundNumber,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
) -> Round:
    """Return one round of the current cycle, or 404 ``round_not_found``."""
    with http_errors():
        return service.get_round(settings.current_cycle, id, rounds)


@router.put("/round/{id}", response_model=RoundOut, summary="Change a round's status")
async def update_round_endpoint(
    id: RoundNumber,
    payload: RoundUpdate,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
) -> Round:
    """Move a round through draft -> active -> closed, or reopen a closed round.

    Response Status:
        200: Status changed, or already had the requested value.
        404: ``round_not_found``.
        409: ``invalid_status_transition`` or ``another_round_active``.
    """
    with http_errors():
        return service.update_round_status(
            settings.current_cycle, id, payload.status, rounds
        )


@router.delete(
    "/round/{id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a round"
)
async def delete_round_endpoint(
    id: RoundNumber,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    domains: DomainsRepository = Depends(get_domains_repository),
) -> None:
    """Delete a draft round that has no questions.

    Response Status:
        204: Round deleted.
        404: ``round_not_found``.
        409: ``round_not_draft`` or ``round_has_questions``.
    """
    with http_errors():
        service.delete_round(settings.current_cycle, id, rounds, questions, domains)
