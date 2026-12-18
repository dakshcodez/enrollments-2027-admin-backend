"""Validation and request-local settings for the enrollment flags."""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import Settings
from app.db.models.app_flags import AppFlags
from app.db.repository import ConfigRepository

RoundNumber = Annotated[int, Field(ge=1, le=99)]


class FlagUpdate(BaseModel):
    """Omit a flag to leave it unchanged. Use [] or an empty string to unpublish all rounds."""

    model_config = ConfigDict(extra="forbid", strict=True, json_schema_extra={"minProperties": 1})

    current_cycle: int | None = Field(default=None, ge=1000, le=9999)
    published_rounds: str | list[RoundNumber] | None = None
    quiz_grace_seconds: int | None = Field(default=None, ge=0, le=2_147_483_647)
    enrollment_open: bool | None = None
    domain_selection_enabled: bool | None = None

    @field_validator("published_rounds")
    @classmethod
    def normalize_rounds(cls, value: str | list[int] | None) -> str | None:
        if value is None:
            return None
        if isinstance(value, str):
            if not value.strip():
                return ""
            parts = [part.strip() for part in value.split(",")]
            if any(not re.fullmatch(r"[0-9]{1,2}", part) or int(part) == 0 for part in parts):
                raise ValueError("Round numbers must be between 1 and 99")
            value = [int(part) for part in parts]
        return ",".join(map(str, dict.fromkeys(value)))

    @model_validator(mode="after")
    def require_changes(self) -> FlagUpdate:
        if not self.model_fields_set or any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("Provide at least one flag and omit unchanged flags instead of sending null")
        return self


def with_app_flags(settings: Settings, flags: AppFlags | None) -> Settings:
    """Create a consistent snapshot for the request without mutating the cached defaults."""
    if flags is None:
        return settings
    return settings.model_copy(update=flags.model_dump(include=set(FlagUpdate.model_fields)))


def update_flags(payload: FlagUpdate, settings: Settings, config: ConfigRepository) -> AppFlags:
    defaults = settings.model_dump(include=set(FlagUpdate.model_fields))
    return config.patch_app_flags(payload.model_dump(exclude_unset=True), defaults)
