"""Admin-only review and status changes for current-cycle applications."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from app.admin import applications as service
from app.admin.applications import ApplicationDetail, ApplicationSummary, StatusUpdate
from app.admin.errors import http_errors
from app.admin.pagination import Page, PageParams
from app.auth.dependencies import get_current_admin
from app.config import Settings
from app.db.models import Admin, Application, ApplicationStatus
from app.db.repository import (
    ApplicationsRepository,
    AttemptsRepository,
    DomainsRepository,
    ResultsRepository,
    RoundsRepository,
    UsersRepository,
)
from app.dependencies import (
    get_applications_repository,
    get_attempts_repository,
    get_domains_repository,
    get_results_repository,
    get_rounds_repository,
    get_runtime_settings,
    get_users_repository,
)

router = APIRouter(
    prefix="/admin/applications",
    tags=["admin-applications"],
    dependencies=[Depends(get_current_admin)],
)

Identifier = Annotated[str, Path(pattern=r"^[^\s#](?:[^#]*[^\s#])?$")]
CodeFilter = Annotated[str | None, Query(pattern=r"^[^\s#](?:[^#]*[^\s#])?$")]


@router.get("", response_model=Page[ApplicationSummary], summary="List current applications")
def list_applications(
    domain: CodeFilter = None,
    subdomain: CodeFilter = None,
    status: ApplicationStatus | None = None,
    params: PageParams = Depends(),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    users: UsersRepository = Depends(get_users_repository),
):
    """Filter by domain code, subdomain code and decision. Search includes student details."""
    with http_errors():
        return service.list_applications(
            settings.current_cycle, params, applications, users, domain, subdomain, status
        )


@router.get(
    "/user/{user_id}",
    response_model=Page[ApplicationSummary],
    summary="List a student's current applications",
)
def list_user_applications(
    user_id: Identifier,
    status: ApplicationStatus | None = None,
    params: PageParams = Depends(),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    users: UsersRepository = Depends(get_users_repository),
):
    with http_errors():
        return service.list_user_applications(
            settings.current_cycle, user_id, params, applications, users, status
        )


@router.get(
    "/subdomain/{subdomain_id}",
    response_model=Page[ApplicationSummary],
    summary="List current applications by subdomain code",
)
def list_subdomain_applications(
    subdomain_id: Identifier,
    domain: CodeFilter = None,
    status: ApplicationStatus | None = None,
    params: PageParams = Depends(),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    users: UsersRepository = Depends(get_users_repository),
    domains: DomainsRepository = Depends(get_domains_repository),
):
    """Optionally supply the parent domain if multiple domains use the same code."""
    with http_errors():
        return service.list_subdomain_applications(
            settings.current_cycle, subdomain_id, params, applications, users, domains,
            domain, status,
        )


@router.get(
    "/{application_id}",
    response_model=ApplicationDetail,
    summary="Review a current application and its round history",
)
def application_detail(
    application_id: Identifier,
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
    users: UsersRepository = Depends(get_users_repository),
    domains: DomainsRepository = Depends(get_domains_repository),
    rounds: RoundsRepository = Depends(get_rounds_repository),
    attempts: AttemptsRepository = Depends(get_attempts_repository),
    results: ResultsRepository = Depends(get_results_repository),
) -> ApplicationDetail:
    """Return each configured round, including unpublished results and no answers."""
    with http_errors():
        return service.application_detail(
            settings.current_cycle, application_id, applications, users, domains,
            rounds, attempts, results,
        )


@router.put(
    "/{application_id}",
    response_model=Application,
    summary="Change an application decision and record the acting admin",
)
def update_status(
    application_id: Identifier,
    payload: StatusUpdate,
    admin: Admin = Depends(get_current_admin),
    settings: Settings = Depends(get_runtime_settings),
    applications: ApplicationsRepository = Depends(get_applications_repository),
) -> Application:
    """Allow all manual transitions. Include expected_status to reject a stale decision."""
    with http_errors():
        return service.update_status(
            settings.current_cycle, application_id, payload, admin.id, applications
        )
