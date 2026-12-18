from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.admin import questions as service
from app.admin.errors import http_errors
from app.admin.schemas import AdminQuestionOut, QuestionCreate, QuestionUpdate
from app.auth.dependencies import get_current_admin
from app.config import Settings
from app.db.models import Question
from app.db.repository import DomainsRepository, QuestionsRepository, RoundsRepository
from app.dependencies import (
    get_runtime_settings,
    get_domains_repository,
    get_questions_repository,
    get_rounds_repository,
)

router = APIRouter(
    prefix="/admin",
    tags=["admin-questions"],
    dependencies=[Depends(get_current_admin)],
)

# A question ID alone does not identify a question: its key also contains the
# round and subdomain, so single-question routes require both.
RoundQuery = Annotated[int, Query(alias="round", ge=1, le=99)]
SubdomainQuery = Annotated[str, Query(min_length=1)]


@router.get(
    "/questions", response_model=list[AdminQuestionOut], summary="List questions"
)
async def list_questions_endpoint(
    round_number: Annotated[int | None, Query(alias="round", ge=1, le=99)] = None,
    subdomain: Annotated[str | None, Query(min_length=1)] = None,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    domains: DomainsRepository = Depends(get_domains_repository),
) -> list[Question]:
    """Return the current cycle's questions with answer keys.

    ``round`` and ``subdomain`` are optional filters.
    """
    return service.list_questions(
        settings.current_cycle, round_number, subdomain, rounds, questions, domains
    )


@router.post(
    "/question",
    response_model=AdminQuestionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a question",
)
async def create_question_endpoint(
    payload: QuestionCreate,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    domains: DomainsRepository = Depends(get_domains_repository),
) -> Question:
    """Create a question; the server generates its ID.

    Response Status:
        201: Question created.
        404: ``round_not_found`` or ``subdomain_not_found``.
        422: Invalid payload, such as an MCQ whose answer is not an option.
    """
    with http_errors():
        return service.create_question(
            settings.current_cycle, payload, rounds, questions, domains
        )


@router.get(
    "/question/{id}", response_model=AdminQuestionOut, summary="Get a question"
)
async def get_question_endpoint(
    id: str,
    round_number: RoundQuery,
    subdomain: SubdomainQuery,
    settings: Settings = Depends(get_runtime_settings),
    questions: QuestionsRepository = Depends(get_questions_repository),
) -> Question:
    """Return one question with its answer key, or 404 ``question_not_found``."""
    with http_errors():
        return service.get_question(
            settings.current_cycle, round_number, subdomain, id, questions
        )


@router.put(
    "/question/{id}", response_model=AdminQuestionOut, summary="Replace a question"
)
async def update_question_endpoint(
    id: str,
    round_number: RoundQuery,
    subdomain: SubdomainQuery,
    payload: QuestionUpdate,
    settings: Settings = Depends(get_runtime_settings),
    questions: QuestionsRepository = Depends(get_questions_repository),
) -> Question:
    """Replace a question's content. Omitted optional fields are reset.

    Response Status:
        200: Question replaced.
        404: ``question_not_found``.
        422: Invalid payload, such as an MCQ whose answer is not an option.
    """
    with http_errors():
        return service.update_question(
            settings.current_cycle, round_number, subdomain, id, payload, questions
        )


@router.delete(
    "/question/{id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a question",
)
async def delete_question_endpoint(
    id: str,
    round_number: RoundQuery,
    subdomain: SubdomainQuery,
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
) -> None:
    """Delete a question while its round is a draft.

    Response Status:
        204: Question deleted.
        404: ``round_not_found`` or ``question_not_found``.
        409: ``round_not_draft``.
    """
    with http_errors():
        service.delete_question(
            settings.current_cycle, round_number, subdomain, id, rounds, questions
        )
