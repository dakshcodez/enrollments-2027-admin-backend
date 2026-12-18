from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict


class AppFlags(BaseModel):
    """Runtime feature flags and cycle configuration.

    These values are sourced from the singleton ``APP_FLAGS`` row in DynamoDB
    once per relevant request, overriding the ``.env`` defaults defined on
    :class:`app.config.Settings`.
    """

    current_cycle: int
    published_rounds: str
    quiz_grace_seconds: int
    enrollment_open: bool
    domain_selection_enabled: bool

    created_at: datetime
    last_modified_at: datetime

    model_config = ConfigDict(extra="forbid")
