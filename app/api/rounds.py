from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status

from app.auth.dependencies import get_current_user
from app.config import Settings
from app.db.models import User
from app.db.repository import (
    ApplicationsRepository,
    AttemptsRepository,
    QuestionsRepository,
    ResponsesRepository,
    ResultsRepository,
    RoundsRepository,
    RoundQuestionConfigRepository,
)
from app.dependencies import (
    get_runtime_settings,
    get_applications_repository,
    get_attempts_repository,
    get_questions_repository,
    get_responses_repository,
    get_results_repository,
    get_round_config_repository,
    get_rounds_repository,
)
from app.rounds.schemas import (
    AttemptResponse,
    RespondRequest,
    ResponseOut,
    ResultResponse,
    RoundStatusResponse,
)
from app.rounds.service import (
    InvalidSubmission,
    RoundAccessDenied,
    RoundConflict,
    RoundResourceNotFound,
    get_round_result,
    get_round_status,
    start_attempt,
    submit_response,
    update_response,
)

router = APIRouter(tags=["rounds"])


def _to_http_exception(exc: Exception) -> HTTPException:
    """Translate domain-level round errors into HTTP responses."""
    if isinstance(exc, RoundResourceNotFound):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, RoundAccessDenied):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, RoundConflict):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, InvalidSubmission):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    raise exc


@router.post(
    "/applications/{application_id}/rounds/{round_id}/attempt",
    response_model=AttemptResponse,
    summary="Start a round attempt",
)
async def attempt_endpoint(
    application_id: str,
    round_id: Annotated[int, Path(ge=1)],
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    results: ResultsRepository = Depends(get_results_repository),
    round_configs: RoundQuestionConfigRepository = Depends(get_round_config_repository),
) -> AttemptResponse:
    """Start an applicant's attempt for a recruitment round and return questions.

    For round 1, draws up to 10 random questions from the subdomain pool and
    enforces a single attempt. For round 2+, returns the round questions and
    can be called multiple times.

    Args:
        application_id (str): Identifier of the user's application.
        round_id (int): Recruitment round number (starting at 1).
        user (User): Authenticated and onboarded current user.
        settings (Settings): Application settings providing ``current_cycle``.
        applications (ApplicationsRepository): Application repository.
        rounds (RoundsRepository): Round repository.
        questions (QuestionsRepository): Question repository.
        attempts (AttemptsRepository): Attempt tracking repository.
        results (ResultsRepository): Result repository for prior-round checks.

    Returns:
        AttemptResponse: Assigned question map keyed by ``question_id``
            (excluding answer keys), plus ``started_at`` and ``expires_at``.

    Raises:
        HTTPException (401): Missing or invalid authentication token.
        HTTPException (403): Incomplete registration, inactive round,
            application not in progress, or prior round not qualified.
        HTTPException (404): Application, round, or questions not found.
        HTTPException (409): Round 1 attempt has already been started.

    Response Status:
        200: Attempt started/retrieved and questions returned.
        401: Unauthorized.
        403: Forbidden by eligibility or round status rules.
        404: Resource not found.
        409: Round 1 attempt already exists.
    """
    try:
        return start_attempt(
            user=user,
            application_id=application_id,
            round_id=round_id,
            settings=settings,
            applications=applications,
            rounds=rounds,
            questions=questions,
            attempts=attempts,
            results=results,
            round_configs=round_configs,
        )
    except (
        RoundResourceNotFound,
        RoundAccessDenied,
        RoundConflict,
        InvalidSubmission,
    ) as exc:
        raise _to_http_exception(exc) from exc


@router.post(
    "/applications/{application_id}/rounds/{round_id}/respond",
    response_model=ResponseOut,
    summary="Submit a response for a question",
)
async def submit_response_endpoint(
    application_id: str,
    round_id: Annotated[int, Path(ge=1)],
    payload: RespondRequest,
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    responses: ResponsesRepository = Depends(get_responses_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> ResponseOut:
    """Submit a single answer for a question within an active round.

    Args:
        application_id (str): Identifier of the user's application.
        round_id (int): Recruitment round number (starting at 1).
        payload (RespondRequest): ``question_id`` and ``response`` text.
        user (User): Authenticated and onboarded current user.
        settings (Settings): Application settings providing ``current_cycle``
            and ``quiz_grace_seconds``.
        applications (ApplicationsRepository): Application repository.
        rounds (RoundsRepository): Round repository.
        questions (QuestionsRepository): Question repository.
        attempts (AttemptsRepository): Attempt tracking repository.
        responses (ResponsesRepository): Response repository.
        results (ResultsRepository): Result repository.

    Returns:
        ResponseOut: The persisted response record.

    Raises:
        HTTPException (400): Invalid MCQ option or empty subjective response.
        HTTPException (401): Missing or invalid authentication token.
        HTTPException (403): Incomplete registration, inactive round, missing
            R1 attempt, unassigned question, or expired attempt timer.
        HTTPException (404): Application, round, or question not found.
        HTTPException (409): Question has already been answered.

    Response Status:
        200: Response recorded.
        400: Invalid answer payload for the question type.
        401: Unauthorized.
        403: Forbidden by eligibility, round status, or timer rules.
        404: Resource not found.
        409: Question already answered.
    """
    try:
        return submit_response(
            user=user,
            application_id=application_id,
            round_id=round_id,
            payload=payload,
            settings=settings,
            applications=applications,
            rounds=rounds,
            questions=questions,
            attempts=attempts,
            responses=responses,
            results=results,
        )
    except (
        RoundResourceNotFound,
        RoundAccessDenied,
        RoundConflict,
        InvalidSubmission,
    ) as exc:
        raise _to_http_exception(exc) from exc


@router.put(
    "/applications/{application_id}/rounds/{round_id}/respond",
    response_model=ResponseOut,
    summary="Update a round 2 submission",
)
async def update_response_endpoint(
    application_id: str,
    round_id: Annotated[int, Path(ge=1)],
    payload: RespondRequest,
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    questions: QuestionsRepository = Depends(get_questions_repository),
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    responses: ResponsesRepository = Depends(get_responses_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> ResponseOut:
    """Modify an existing round 2 submission before the round closes.

    Args:
        application_id (str): Identifier of the user's application.
        round_id (int): Recruitment round number (must be 2).
        payload (RespondRequest): ``question_id`` and updated ``response``.
        user (User): Authenticated and onboarded current user.
        settings (Settings): Application settings.
        applications (ApplicationsRepository): Application repository.
        rounds (RoundsRepository): Round repository.
        questions (QuestionsRepository): Question repository.
        attempts (AttemptsRepository): Attempt tracking repository.
        responses (ResponsesRepository): Response repository.
        results (ResultsRepository): Result repository.

    Returns:
        ResponseOut: Updated response record with refreshed ``last_modified_at``.

    Raises:
        HTTPException (400): Invalid answer format.
        HTTPException (401): Missing or invalid authentication token.
        HTTPException (403): Round is not 2, round is inactive, or deadline passed.
        HTTPException (404): Application, round, question, or existing response not found.

    Response Status:
        200: Response updated.
        400: Invalid answer payload.
        401: Unauthorized.
        403: Editing disallowed for this round or state.
        404: Existing response or resource not found.
    """
    try:
        return update_response(
            user=user,
            application_id=application_id,
            round_id=round_id,
            payload=payload,
            settings=settings,
            applications=applications,
            rounds=rounds,
            questions=questions,
            attempts=attempts,
            responses=responses,
            results=results,
        )
    except (
        RoundResourceNotFound,
        RoundAccessDenied,
        RoundConflict,
        InvalidSubmission,
    ) as exc:
        raise _to_http_exception(exc) from exc


@router.get(
    "/applications/{application_id}/rounds/{round_id}/result",
    response_model=ResultResponse,
    summary="Get my round result",
)
async def result_endpoint(
    application_id: str,
    round_id: Annotated[int, Path(ge=1)],
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> ResultResponse:
    """Retrieve the authenticated user's result for a round once published.

    Returns ``{"published": false, "result": null}`` with HTTP 200 if results
    for the requested round have not been published yet.

    Args:
        application_id (str): Identifier of the user's application.
        round_id (int): Recruitment round number (starting at 1).
        user (User): Authenticated and onboarded current user.
        settings (Settings): Application settings providing ``current_cycle``
            and ``published_round_list``.
        applications (ApplicationsRepository): Application repository.
        rounds (RoundsRepository): Round repository.
        results (ResultsRepository): Result repository.

    Returns:
        ResultResponse: Publication status and, when published, the ``RoundResultOut``.

    Raises:
        HTTPException (401): Missing or invalid authentication token.
        HTTPException (403): Incomplete registration.
        HTTPException (404): Application, round, or published result not found.

    Response Status:
        200: Either ``{"published": false}`` or ``{"published": true, "result": ...}``.
        401: Unauthorized.
        403: Registration incomplete or disallowed account.
        404: Resource or published result not found.
    """
    try:
        return get_round_result(
            user=user,
            application_id=application_id,
            round_id=round_id,
            settings=settings,
            applications=applications,
            rounds=rounds,
            results=results,
        )
    except (
        RoundResourceNotFound,
        RoundAccessDenied,
        RoundConflict,
        InvalidSubmission,
    ) as exc:
        raise _to_http_exception(exc) from exc


@router.get(
    "/rounds/{round_id}/status",
    response_model=RoundStatusResponse,
    summary="Get round status",
)
async def round_status_endpoint(
    round_id: Annotated[int, Path(ge=1)],
    settings: Settings = Depends(get_runtime_settings),
    rounds: RoundsRepository = Depends(get_rounds_repository),
) -> RoundStatusResponse:
    """Get the lifecycle status of a round.

    Args:
        round_id: Recruitment round number (starting at 1).
        settings: Application settings providing ``current_cycle``.
        rounds: Round repository.

    Returns:
        RoundStatusResponse: The round's status (``draft``, ``active``,
            or ``closed``).

    Raises:
        HTTPException (404): Round not found.
    """
    try:
        round_status = get_round_status(settings.current_cycle, round_id, rounds)
    except RoundResourceNotFound as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e
    return RoundStatusResponse(status=round_status)
