"""Application review and manual decisions for enrollment administrators."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from app.admin.errors import AdminConflict, AdminResourceNotFound
from app.admin.pagination import PageParams, matches, paginate
from app.admin.users import UserOut, get_user
from app.db import ConditionFailedError
from app.db.models import (
    Application,
    ApplicationStatus,
    Domain,
    RoundAttempt,
    RoundResult,
    RoundStatus,
    Subdomain,
    User,
)
from app.db.repository import (
    ApplicationsRepository,
    AttemptsRepository,
    DomainsRepository,
    ResultsRepository,
    RoundsRepository,
    UsersRepository,
)


class StatusUpdate(BaseModel):
    status: ApplicationStatus
    expected_status: ApplicationStatus | None = None

    model_config = ConfigDict(extra="forbid")


class ApplicationSummary(Application):
    user: UserOut | None


class ApplicationRound(BaseModel):
    number: int
    status: RoundStatus
    attempt: RoundAttempt | None
    result: RoundResult | None


class ApplicationDetail(ApplicationSummary):
    domain: Domain | None
    subdomain: Subdomain | None
    rounds: list[ApplicationRound]


def _matches_application(q: str, application: Application, user: User | None) -> bool:
    return matches(
        q, application.id, application.user_id, application.domain_code,
        application.subdomain_code, application.status.value,
    ) or bool(user and matches(q, user.name, user.reg_no, user.email, user.mobile_no, user.username))


def application_page(
    records: list[Application],
    params: PageParams,
    users: UsersRepository,
    status: ApplicationStatus | None,
    user: User | None = None,
) -> dict:
    if status is not None:
        records = [record for record in records if record.status == status]
    # Searching a student's details needs profiles before pagination. Otherwise
    # fetch only the visible page, de-duplicating applicants with several tracks.
    profiles = {user.id: user} if user else None
    if params.q:
        if profiles is None:
            profiles = users.get_users_by_ids({record.user_id for record in records})
        records = [
            record for record in records
            if _matches_application(params.q, record, profiles.get(record.user_id))
        ]
    page = paginate(sorted(records, key=lambda record: (record.id, record.user_id)), params)
    if profiles is None:
        profiles = users.get_users_by_ids({record.user_id for record in page["items"]})
    page["items"] = [
        ApplicationSummary(**record.model_dump(), user=profiles.get(record.user_id))
        for record in page["items"]
    ]
    return page


def list_applications(
    cycle: int,
    params: PageParams,
    applications: ApplicationsRepository,
    users: UsersRepository,
    domain: str | None,
    subdomain: str | None,
    status: ApplicationStatus | None,
) -> dict:
    if domain or subdomain:
        records = applications.get_applications_by_domain(cycle, domain, subdomain)
    elif status is not None:
        records = applications.get_applications_by_status(cycle, status)
    else:
        records = applications.get_applications_by_cycle(cycle)
    return application_page(records, params, users, status)


def list_user_applications(
    cycle: int,
    user_id: str,
    params: PageParams,
    applications: ApplicationsRepository,
    users: UsersRepository,
    status: ApplicationStatus | None,
) -> dict:
    user = get_user(user_id, users)
    records = applications.get_applications_from_user(user_id, cycle)
    return application_page(records, params, users, status, user)


def list_subdomain_applications(
    cycle: int,
    subdomain: str,
    params: PageParams,
    applications: ApplicationsRepository,
    users: UsersRepository,
    domains: DomainsRepository,
    domain: str | None,
    status: ApplicationStatus | None,
) -> dict:
    records = applications.get_applications_by_domain(cycle, domain, subdomain)
    if not records and not any(sub.code == subdomain for sub in domains.get_subdomains(domain)):
        raise AdminResourceNotFound("subdomain_not_found")
    return application_page(records, params, users, status)


def require_application(
    cycle: int, application_id: str, applications: ApplicationsRepository
) -> Application:
    try:
        record = applications.get_application_by_id(cycle, application_id)
    except ConditionFailedError as exc:
        raise AdminConflict("ambiguous_application_id") from exc
    if record is None:
        raise AdminResourceNotFound("application_not_found")
    return record


def application_detail(
    cycle: int,
    application_id: str,
    applications: ApplicationsRepository,
    users: UsersRepository,
    domains: DomainsRepository,
    rounds: RoundsRepository,
    attempts: AttemptsRepository,
    results: ResultsRepository,
) -> ApplicationDetail:
    record = require_application(cycle, application_id, applications)
    return ApplicationDetail(
        **record.model_dump(),
        user=users.get_user(record.user_id),
        domain=domains.get_domain(record.domain_code),
        subdomain=domains.get_subdomain(record.domain_code, record.subdomain_code),
        rounds=[
            ApplicationRound(
                number=r.number,
                status=r.status,
                attempt=attempts.get_attempt(cycle, r.number, application_id),
                result=results.get_result(cycle, r.number, application_id),
            )
            for r in rounds.get_rounds(cycle)
        ],
    )


def update_status(
    cycle: int,
    application_id: str,
    payload: StatusUpdate,
    admin_id: str,
    applications: ApplicationsRepository,
) -> Application:
    record = require_application(cycle, application_id, applications)
    if payload.expected_status is not None and record.status != payload.expected_status:
        raise AdminConflict("application_changed")
    try:
        return applications.override_status(record, payload.status, admin_id)
    except ConditionFailedError as exc:
        raise AdminConflict("application_changed") from exc
