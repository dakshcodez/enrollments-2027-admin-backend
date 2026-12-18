from functools import lru_cache
from typing import Annotated

from fastapi import Depends

from app.admin.flags import with_app_flags
from app.config import Settings, get_settings
from app.db import Database
from app.db.repository import (
    AdminsRepository,
    ApplicationsRepository,
    AttemptsRepository,
    ConfigRepository,
    DomainsRepository,
    QuestionsRepository,
    ResponsesRepository,
    ResultsRepository,
    RoundsRepository,
    RoundQuestionConfigRepository,
    UsersRepository,
)


@lru_cache
def get_database() -> Database:
    """
    Gets the Database class instance

    The instance is supposed to be a singleton and shared across
    all repository classes
    """
    return Database()


def get_config_repository(
    db: Annotated[Database, Depends(get_database)],
) -> ConfigRepository:
    """
    Provides a ConfigRepository bound to the shared Database instance
    """
    return ConfigRepository(db)


def get_runtime_settings(
    settings: Annotated[Settings, Depends(get_settings)],
    config: Annotated[ConfigRepository, Depends(get_config_repository)],
) -> Settings:
    """Read flags once per request so updates apply to every worker."""
    return with_app_flags(settings, config.get_app_flags())


def get_users_repository(
    db: Annotated[Database, Depends(get_database)],
) -> UsersRepository:
    """
    Provides a UsersRepository bound to the shared Database instance
    """
    return UsersRepository(db)


def get_admins_repository(
    db: Annotated[Database, Depends(get_database)],
) -> AdminsRepository:
    """
    Provides an AdminsRepository bound to the shared Database instance
    """
    return AdminsRepository(db)


def get_rounds_repository(
    db: Annotated[Database, Depends(get_database)],
) -> RoundsRepository:
    return RoundsRepository(db)


def get_results_repository(
    db: Annotated[Database, Depends(get_database)],
) -> ResultsRepository:
    return ResultsRepository(db)


def get_domains_repository(
    db: Annotated[Database, Depends(get_database)],
) -> DomainsRepository:
    return DomainsRepository(db)


def get_applications_repository(
    db: Annotated[Database, Depends(get_database)],
) -> ApplicationsRepository:
    return ApplicationsRepository(db)


def get_questions_repository(
    db: Annotated[Database, Depends(get_database)],
) -> QuestionsRepository:
    return QuestionsRepository(db)


def get_round_config_repository(
    db: Annotated[Database, Depends(get_database)],
) -> RoundQuestionConfigRepository:
    """
    Provides a RoundQuestionConfigRepository bound to the shared Database instance
    """
    return RoundQuestionConfigRepository(db)


def get_responses_repository(
    db: Annotated[Database, Depends(get_database)],
    applications: Annotated[ApplicationsRepository, Depends(get_applications_repository)],
) -> ResponsesRepository:
    return ResponsesRepository(db, applications)


def get_attempts_repository(
    db: Annotated[Database, Depends(get_database)],
) -> AttemptsRepository:
    return AttemptsRepository(db)
