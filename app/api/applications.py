"""Authenticated application selection and dashboard routes."""

from fastapi import APIRouter, Depends, HTTPException, Response, status

from app.applications.schemas import ApplicationOut, CreateApplicationRequest, DashboardResponse
from app.applications.service import (
    ApplicationAccessDenied, ApplicationConflict, ApplicationNotFound, InvalidApplication,
    create_application, get_dashboard, withdraw_application,
)
from app.auth.dependencies import get_current_user
from app.config import Settings
from app.db import DatabaseError
from app.db.models import User
from app.db.repository import (
    ApplicationsRepository, AttemptsRepository, DomainsRepository,
    ResultsRepository, RoundsRepository,
)
from app.dependencies import (
    get_runtime_settings,
    get_applications_repository, get_attempts_repository, get_domains_repository,
    get_results_repository, get_rounds_repository,
)

router = APIRouter(tags=["applications"])


@router.get("/application", response_model=list[ApplicationOut], summary="List my applications")
def list_applications_endpoint(
    user: User = Depends(get_current_user),
    applications: ApplicationsRepository = Depends(get_applications_repository),
) -> list[ApplicationOut]:
    """Return all applications owned by the signed-in user, including status."""
    try:
        return [ApplicationOut.model_validate(app) for app in applications.get_applications_from_user(user.id)]
    except DatabaseError as exc:
        raise HTTPException(status_code=503, detail="database_unavailable") from exc


@router.post("/application", response_model=ApplicationOut, status_code=status.HTTP_201_CREATED,
             summary="Create my application")
def create_application_endpoint(
    payload: CreateApplicationRequest,
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    domains: DomainsRepository = Depends(get_domains_repository),
) -> ApplicationOut:
    """Create a current-cycle application; reject disabled selection or duplicates.

    Returns 201 on creation, 400 for an invalid catalog selection, 403 when
    enrollment or selection is disabled, and 409 for a duplicate application.
    User identity, cycle, status, ID, and timestamps are assigned by the server.
    """
    try:
        return create_application(user, payload, settings, applications, domains)
    except ApplicationAccessDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ApplicationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except InvalidApplication as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except DatabaseError as exc:
        raise HTTPException(status_code=503, detail="database_unavailable") from exc


@router.delete(
    "/application/{application_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    summary="Withdraw my application",
)
def withdraw_application_endpoint(
    application_id: str,
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
) -> Response:
    """Withdraw before starting any round while enrollment and selection are open.

    Returns 204 on success, 404 for a missing or unowned application, 403 for
    an inactive cycle or closed window, and 409 for an application that has
    progressed or changed concurrently. Existing round activity is retained.
    """
    try:
        withdraw_application(user, application_id, settings, applications)
    except ApplicationNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ApplicationAccessDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ApplicationConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except DatabaseError as exc:
        raise HTTPException(status_code=503, detail="database_unavailable") from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/dashboard", response_model=DashboardResponse, summary="Get my application dashboard")
def dashboard_endpoint(
    user: User = Depends(get_current_user),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> DashboardResponse:
    """Return owned applications with round status, attempt state, and published results."""
    try:
        return get_dashboard(user, settings, applications, rounds, attempts, results)
    except DatabaseError as exc:
        raise HTTPException(status_code=503, detail="database_unavailable") from exc
