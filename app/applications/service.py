"""Application creation and dashboard composition for authenticated applicants."""

from datetime import datetime, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5

from app.applications.schemas import (
    ApplicationOut, CreateApplicationRequest, DashboardApplication,
    DashboardResponse, DashboardRound,
)
from app.config import Settings
from app.db import ConditionFailedError
from app.db.models import Application, ApplicationStatus, ResultStatus, RoundStatus, User
from app.db.repository import (
    ApplicationsRepository, AttemptsRepository, DomainsRepository,
    ResultsRepository, RoundsRepository,
)
from app.rounds.schemas import RoundResultOut


class ApplicationAccessDenied(Exception):
    """Enrollment or selection settings prohibit the operation."""


class ApplicationConflict(Exception):
    """An application is duplicated, finalized, or has round activity."""


class ApplicationNotFound(Exception):
    """The application is missing or is not owned by the current user."""


class InvalidApplication(Exception):
    """The selection does not match the domain catalog."""


def create_application(
    user: User,
    payload: CreateApplicationRequest,
    settings: Settings,
    applications: ApplicationsRepository,
    domains: DomainsRepository,
) -> ApplicationOut:
    """Validate the current-cycle selection and persist a new application.

    A deterministic ID makes concurrent creates for the same user, cycle,
    and subdomain contend on the same conditional DynamoDB write.
    """
    if not settings.enrollment_open:
        raise ApplicationAccessDenied("enrollment_closed")
    if not settings.domain_selection_enabled:
        raise ApplicationAccessDenied("domain_selection_disabled")
    if domains.get_domain(payload.domain) is None:
        raise InvalidApplication("invalid_domain")
    if domains.get_subdomain(payload.domain, payload.subdomain) is None:
        raise InvalidApplication("invalid_subdomain")

    existing = applications.get_applications_from_user(user.id, settings.current_cycle)
    if any(app.subdomain_code == payload.subdomain for app in existing):
        raise ApplicationConflict("application_already_exists")

    existing_domains = {app.domain_code for app in existing}
    if payload.domain not in existing_domains and len(existing_domains) >= 2:
        raise InvalidApplication("domain_limit_exceeded")

    now = datetime.now(timezone.utc)
    application = Application(
        id=uuid5(NAMESPACE_URL, repr((user.id, settings.current_cycle, payload.subdomain))).hex,
        user_id=user.id,
        cycle=settings.current_cycle,
        domain_code=payload.domain,
        subdomain_code=payload.subdomain,
        created_at=now,
        last_modified_at=now,
    )
    try:
        saved = applications.create_application(application, require_user=True)
    except ConditionFailedError as exc:
        if not applications.has_applications_for_user(user.id):
            raise ApplicationConflict("profile_changed") from exc
        raise ApplicationConflict("application_already_exists") from exc
    except ValueError as exc:
        # The repository also checks legacy applications with arbitrary IDs.
        # Re-read to distinguish a duplicate from invalid stored data.
        if any(
            app.subdomain_code == payload.subdomain
            for app in applications.get_applications_from_user(user.id, settings.current_cycle)
        ):
            raise ApplicationConflict("application_already_exists") from exc
        raise
    return ApplicationOut.model_validate(saved)


def withdraw_application(
    user: User,
    application_id: str,
    settings: Settings,
    applications: ApplicationsRepository,
) -> None:
    """Withdraw an owned, current-cycle application before any round activity.

    Requires enrollment and domain selection to be open, an in-progress
    application, and no start lock, attempts, responses, or results. Historical
    applications are retained. A successful withdrawal deletes only the
    application record, allowing a fresh selection during the open window.
    """
    application = applications.get_application(user.id, settings.current_cycle, application_id)
    if application is None:
        if any(app.id == application_id for app in applications.get_applications_from_user(user.id)):
            raise ApplicationAccessDenied("inactive_cycle")
        raise ApplicationNotFound("application_not_found")
    if not settings.enrollment_open:
        raise ApplicationAccessDenied("enrollment_closed")
    if not settings.domain_selection_enabled:
        raise ApplicationAccessDenied("domain_selection_disabled")
    if application.status is not ApplicationStatus.IN_PROGRESS:
        raise ApplicationConflict("application_not_in_progress")
    if applications.has_round_activity(application):
        raise ApplicationConflict("application_has_activity")
    try:
        applications.delete_unstarted_application(application)
    except ConditionFailedError as exc:
        if applications.get_application(user.id, application.cycle, application_id) is None:
            raise ApplicationNotFound("application_not_found") from exc
        raise ApplicationConflict("application_changed_or_started") from exc


def get_dashboard(
    user: User,
    settings: Settings,
    applications: ApplicationsRepository,
    rounds: RoundsRepository,
    attempts: AttemptsRepository,
    results: ResultsRepository,
) -> DashboardResponse:
    """Compose owned applications and round progress across enrollment cycles.

    Publication settings apply only to the current cycle. Draft rounds are
    omitted and unpublished results never contribute scores or outcomes.
    """
    entries = []
    rounds_by_cycle = {}
    now = datetime.now(timezone.utc)
    for application in applications.get_applications_from_user(user.id):
        if application.cycle not in rounds_by_cycle:
            rounds_by_cycle[application.cycle] = rounds.get_rounds(application.cycle)
        progress = []
        published = set(settings.published_round_list) if application.cycle == settings.current_cycle else set()
        for round_ in rounds_by_cycle[application.cycle]:
            if round_.status is RoundStatus.DRAFT:
                continue
            attempt = attempts.get_attempt(application.cycle, round_.number, application.id)
            result = results.get_result(application.cycle, round_.number, application.id) if round_.number in published else None
            state = "locked"
            if result is not None:
                state = "qualified" if result.status is ResultStatus.QUALIFIED else "disqualified"
            elif round_.status is RoundStatus.CLOSED:
                state = "awaiting_result"
            elif application.status is ApplicationStatus.IN_PROGRESS:
                previous = results.get_result(application.cycle, round_.number - 1, application.id) if round_.number > 1 else None
                if round_.number == 1 or (previous is not None and previous.status is ResultStatus.QUALIFIED):
                    state = "available"
                    if attempt is not None:
                        state = "in_progress"
                        if attempt.expires_at and now > attempt.expires_at + timedelta(seconds=settings.quiz_grace_seconds):
                            state = "expired"
            progress.append(DashboardRound(
                number=round_.number, status=round_.status, state=state,
                started_at=attempt.started_at if attempt else None,
                expires_at=attempt.expires_at if attempt else None,
                result=RoundResultOut.model_validate(result) if result else None,
            ))
        entries.append(DashboardApplication(
            **ApplicationOut.model_validate(application).model_dump(), rounds=progress,
        ))
    return DashboardResponse(applications=entries)
