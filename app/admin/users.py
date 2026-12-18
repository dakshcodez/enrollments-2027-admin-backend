"""Admin access to preloaded student profiles."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated
from uuid import uuid4

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)

from app.db import ConditionFailedError, Database
from app.db.models import User
from app.db.repository import ApplicationsRepository, UsersRepository

from .errors import AdminConflict, AdminResourceNotFound
from .pagination import PageParams, matches, paginate


def _uppercase(value: object) -> object:
    return value.strip().upper() if isinstance(value, str) else value


Registration = Annotated[
    str, Field(pattern=r"^[0-9]{2}[A-Z]{3}[0-9]{4}$"), BeforeValidator(_uppercase)
]
Name = Annotated[str, Field(min_length=1, max_length=255)]
Mobile = Annotated[str, Field(pattern=r"^(?:\+91)?[0-9]{10}$")]


class _Payload(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    @field_validator("name", "email", check_fields=False)
    @classmethod
    def reject_reserved_prefix(cls, value: str | None) -> str | None:
        if value is not None and value.startswith(Database.DATETIME_PREFIX):
            raise ValueError("Reserved storage prefix")
        return value


class UserCreate(_Payload):
    name: Name
    reg_no: Registration
    email: EmailStr
    mobile_no: Mobile


class UserUpdate(_Payload):
    """Only supplied fields change. A supplied value cannot be null."""

    name: Name | None = None
    reg_no: Registration | None = None
    email: EmailStr | None = None
    mobile_no: Mobile | None = None

    @model_validator(mode="after")
    def validate_changes(self) -> UserUpdate:
        if not self.model_fields_set:
            raise ValueError("Supply at least one profile field")
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Profile fields cannot be null")
        return self


class UserOut(BaseModel):
    """Public profile fields, including any username selected on first login."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    reg_no: str
    email: EmailStr
    mobile_no: str | None
    username: str | None
    created_at: datetime
    last_modified_at: datetime


def list_users(
    users: UsersRepository,
    params: PageParams,
    reg_no: str | None,
    email: str | None,
) -> dict:
    profiles = [
        user
        for user in users.get_users()
        if (reg_no is None or user.reg_no == reg_no)
        and (email is None or user.email.casefold() == email.casefold())
        and matches(
            params.q, user.id, user.name, user.reg_no, user.email, user.mobile_no, user.username
        )
    ]
    profiles.sort(key=lambda user: (user.reg_no, user.id))
    return paginate(profiles, params)


def get_user(user_id: str, users: UsersRepository) -> User:
    user = users.get_user(user_id)
    if user is None:
        raise AdminResourceNotFound("user_not_found")
    return user


def _check_unique(user: User, users: UsersRepository) -> None:
    # Profiles imported before identity reservations were introduced have no lock.
    for existing in users.get_users():
        if existing.id != user.id and (
            existing.reg_no == user.reg_no or existing.email.casefold() == user.email.casefold()
        ):
            raise AdminConflict("user_already_exists")


def create_user(payload: UserCreate, users: UsersRepository) -> User:
    now = datetime.now(timezone.utc)
    user = User(
        id=uuid4().hex, created_at=now, last_modified_at=now, **payload.model_dump()
    )
    _check_unique(user, users)
    try:
        users.create_user(user, reserve_identity=True)
    except ConditionFailedError as exc:
        raise AdminConflict("user_already_exists") from exc
    return user


def update_user(user_id: str, payload: UserUpdate, users: UsersRepository) -> User:
    current = get_user(user_id, users)
    updated = current.model_copy(update=payload.model_dump(exclude_unset=True))
    updated.last_modified_at = datetime.now(timezone.utc)
    if current.reg_no != updated.reg_no or current.email.casefold() != updated.email.casefold():
        _check_unique(updated, users)
    try:
        users.update_profile(current, updated)
    except ConditionFailedError as exc:
        raise AdminConflict("user_update_conflict") from exc
    return updated


def delete_user(
    user_id: str, users: UsersRepository, applications: ApplicationsRepository
) -> None:
    # Read the revision first so a new application racing the check prevents deletion.
    user, revision = users.get_user_with_revision(user_id)
    if user is None:
        raise AdminResourceNotFound("user_not_found")
    if applications.has_applications_for_user(user_id):
        raise AdminConflict("user_has_applications")
    try:
        users.delete_profile(user, revision)
    except ConditionFailedError as exc:
        raise AdminConflict("user_delete_conflict") from exc
