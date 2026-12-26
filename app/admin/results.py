"""Result management rules for admins.

Expected order: score submissions, close the round, apply a cutoff for each
subdomain, then publish the round through the app flags.
"""

from __future__ import annotations

from datetime import datetime, timezone

from app.admin.applications import require_application, unique_applications
from app.admin.errors import AdminConflict, AdminInvalidInput, AdminResourceNotFound
from app.admin.grading import calculate_grade
from app.admin.questions import require_subdomain
from app.admin.rounds import get_round
from app.admin.schemas import MAX_SCORE, AdminResultOut, CutoffRequest, CutoffResponse, ResultWrite
from app.config import Settings
from app.db import ConditionFailedError
from app.db.models import Application, ResultStatus, Round, RoundResult, RoundStatus, User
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


def _to_out(
    result: RoundResult, application: Application | None, applicant: User | None
) -> AdminResultOut:
    """Join the saved decision with current names without exposing the full profile."""
    return AdminResultOut(
        **result.model_dump(exclude={"cutoff"}),
        cutoff=result.cutoff if result.status is not ResultStatus.PENDING else None,
        user_id=application.user_id if application else None,
        applicant_name=applicant.name if applicant else None,
        subdomain_code=application.subdomain_code if application else None,
    )


def review_blocker(settings: Settings, record: Round, cutoff: str | None = None) -> str | None:
    """Use the same eligibility rules for evaluation details and actual writes."""
    if record.status is RoundStatus.DRAFT:
        return "round_not_closed"
    if record.number in settings.published_round_list:
        return "round_published"
    if record.grading_in_progress:
        return "grading_in_progress"
    if record.cutoff_in_progress and record.cutoff_in_progress != cutoff:
        return f"Finish or retry the {record.cutoff_in_progress} cutoff first."
    return None


def _reviewable_round(
    settings: Settings, number: int, rounds: RoundsRepository, cutoff: str | None = None
) -> Round:
    record = get_round(settings.current_cycle, number, rounds)
    if reason := review_blocker(settings, record, cutoff):
        raise AdminConflict(reason)
    return record


def post_result(
    settings: Settings,
    round_number: int,
    application_id: str,
    payload: ResultWrite,
    rounds: RoundsRepository,
    applications: ApplicationsRepository,
    results: ResultsRepository,
    users: UsersRepository,
    attempts: AttemptsRepository,
    questions: QuestionsRepository,
    responses: ResponsesRepository,
    *,
    initial_only: bool = False,
) -> AdminResultOut:
    """Record a changed score as pending, preserving the decision on retries."""
    cycle = settings.current_cycle
    record = _reviewable_round(settings, round_number, rounds)
    application = require_application(cycle, application_id, applications)
    if application.user_id != payload.user_id:
        raise AdminResourceNotFound("application_not_found")
    applicant = users.get_user(application.user_id)
    existing = results.get_result(cycle, round_number, application_id)
    # The score_write transaction also uses attribute_not_exists(PK) on insert.
    if initial_only and existing is not None:
        raise AdminConflict("score_already_recorded")
    score = payload.score
    mcq_score = None
    if initial_only or payload.written_score is not None:
        attempt = attempts.get_attempt(cycle, round_number, application_id)
        pool = questions.get_questions_for_subdomain(cycle, round_number, application.subdomain_code)
        answers = responses.get_responses_from_application(cycle, round_number, application_id, consistent_read=True)
        if initial_only and not answers:
            raise AdminConflict("no_submitted_answers")
        grade = calculate_grade(attempt.question_ids, {q.id: q for q in pool}, answers) if attempt else None
        if payload.written_score is not None:
            if not grade or not grade.written_questions:
                raise AdminConflict("mixed_attempt_required")
            mcq_score = grade.earned
            score = mcq_score + payload.written_score
            if payload.written_score + grade.possible > MAX_SCORE:
                raise AdminInvalidInput("Written marks plus possible MCQ marks exceed the maximum score.")
        elif grade:
            if grade.written_questions:
                raise AdminInvalidInput("written_score_required")
            if score != grade.earned:
                raise AdminConflict("mcq_score_fixed")
            mcq_score = grade.earned
    if existing is not None and existing.score == score:
        if payload.written_score is None or existing.written_score == payload.written_score:
            return _to_out(existing, application, applicant)

    now = datetime.now(timezone.utc)
    result = RoundResult(
        cycle=cycle,
        round_number=round_number,
        application_id=application_id,
        score=score,
        mcq_score=mcq_score,
        written_score=payload.written_score,
        status=existing.status if existing and existing.score == score else ResultStatus.PENDING,
        cutoff=existing.cutoff if existing and existing.score == score else None,
        created_at=existing.created_at if existing is not None else now,
        last_modified_at=now,
    )
    try:
        rounds.save_review(
            record, settings.published_rounds,
            score_write=results.score_write(result, application.user_id, existing),
        )
    except ConditionFailedError as exc:
        raise AdminConflict("round_changed") from exc
    return _to_out(result, application, applicant)


def list_round_results(
    cycle: int,
    round_number: int,
    rounds: RoundsRepository,
    applications: ApplicationsRepository,
    results: ResultsRepository,
    users: UsersRepository,
) -> list[AdminResultOut]:
    """Return the round leaderboard, highest score first."""
    get_round(cycle, round_number, rounds)
    # Read the base table so the first refresh after a correction reflects it.
    ranked = sorted(
        results.get_latest_results_for_round(cycle, round_number),
        key=lambda result: result.score,
        reverse=True,
    )
    if not ranked:
        return []
    scored = {result.application_id for result in ranked}
    by_id = unique_applications(applications.get_applications_by_cycle(cycle), scored)
    profiles = users.get_users_by_ids({app.user_id for app in by_id.values()})
    rows = []
    for result in ranked:
        application = by_id.get(result.application_id)
        applicant = profiles.get(application.user_id) if application else None
        rows.append(_to_out(result, application, applicant))
    return rows


def get_user_round_results(
    cycle: int,
    round_number: int,
    user_id: str,
    rounds: RoundsRepository,
    users: UsersRepository,
    applications: ApplicationsRepository,
    results: ResultsRepository,
) -> list[AdminResultOut]:
    """Return a user's results in a round, one per application that has a score."""
    get_round(cycle, round_number, rounds)
    applicant = users.get_user(user_id)
    if applicant is None:
        raise AdminResourceNotFound("user_not_found")
    records = applications.get_applications_by_cycle(cycle)
    owned_ids = {app.id for app in records if app.user_id == user_id}
    owned = unique_applications(records, owned_ids)
    return [
        _to_out(result, owned[app_id], applicant)
        for app_id in sorted(owned)
        if (result := results.get_result(cycle, round_number, app_id)) is not None
    ]


def apply_cutoff(
    settings: Settings,
    round_number: int,
    payload: CutoffRequest,
    rounds: RoundsRepository,
    domains: DomainsRepository,
    applications: ApplicationsRepository,
    results: ResultsRepository,
) -> CutoffResponse:
    """Qualify every scored application in a subdomain with ``score >= cutoff``.

    The rest are disqualified. Applications without a result are untouched.
    Applying a cutoff again replaces the earlier outcome, so a run that fails
    part-way can simply be repeated.
    """
    cycle = settings.current_cycle
    record = _reviewable_round(settings, round_number, rounds, payload.subdomain)
    if record.status is not RoundStatus.CLOSED:
        raise AdminConflict("round_not_closed")
    require_subdomain(payload.subdomain, domains)
    records = applications.get_applications_by_cycle(cycle)
    matching_ids = {app.id for app in records if app.subdomain_code == payload.subdomain}
    selected = unique_applications(records, matching_ids)

    # The marker prevents publication midway through a large cutoff, even when
    # it is being reapplied to previously final scores. An interrupted run can
    # be retried for the same subdomain, invalidating the previous revision.
    review = rounds.save_review(record, settings.published_rounds, cutoff=payload.subdomain)
    qualified = disqualified = skipped = 0
    for result in results.get_latest_results_for_round(cycle, round_number):
        if result.application_id not in selected:
            continue
        passed = result.score >= payload.cutoff
        status = ResultStatus.QUALIFIED if passed else ResultStatus.DISQUALIFIED
        try:
            results.update_result_status(result, status, review, payload.cutoff)
        except ConditionFailedError:
            skipped += 1
            continue
        if passed:
            qualified += 1
        else:
            disqualified += 1

    # A skipped write may leave an old, final decision in place. Keep the
    # marker until a complete retry has applied the same cutoff to everyone.
    if not skipped:
        rounds.save_review(review, settings.published_rounds)
    return CutoffResponse(
        round_number=round_number,
        subdomain=payload.subdomain,
        cutoff=payload.cutoff,
        qualified=qualified,
        disqualified=disqualified,
        skipped=skipped,
    )
