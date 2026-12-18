"""Persistence for the application feature flags singleton."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from boto3.dynamodb.conditions import Attr
from pydantic import ValidationError

from ..db import ConditionFailedError, Database, DatabaseError
from ..models.app_flags import AppFlags


class ConfigRepository:
    """Repository for the singleton ``APP_FLAGS`` configuration row.

    Uses the single-table item layout:
        - ``PK``: ``APP_FLAGS``
        - ``SK``: ``SELF``

    The first administrator update can initialize a missing row.
    """

    PK = "APP_FLAGS"
    SK = "SELF"

    def __init__(self, db: Database) -> None:
        """Initialize the repository with a shared Database dependency.

        Args:
            db: Shared DynamoDB ``Database`` instance.
        """
        self.db = db

    def _to_item(self, flags: AppFlags) -> dict[str, Any]:
        """Convert an ``AppFlags`` model into an item dictionary.

        Args:
            flags: Validated flags model, including caller-supplied timestamps.

        Returns:
            dict[str, Any]: Item attributes; Database performs DynamoDB value serialization.
        """
        return {
            self.db.PK: self.PK,
            self.db.SK: self.SK,
            "current_cycle": flags.current_cycle,
            "published_rounds": flags.published_rounds,
            "quiz_grace_seconds": flags.quiz_grace_seconds,
            "enrollment_open": flags.enrollment_open,
            "domain_selection_enabled": flags.domain_selection_enabled,
            "created_at": flags.created_at,
            "last_modified_at": flags.last_modified_at,
        }

    def _from_item(self, item: dict[str, Any]) -> AppFlags:
        # Table keys and other storage metadata should never reach the API.
        try:
            return AppFlags.model_validate({k: item[k] for k in AppFlags.model_fields if k in item})
        except ValidationError as exc:
            raise DatabaseError("Invalid APP_FLAGS row") from exc

    def get_app_flags(self) -> AppFlags | None:
        """Retrieve the singleton application flags row.

        Returns:
            AppFlags | None: The parsed flags row, or None when the row is
            absent (callers fall back to ``.env`` defaults).
        """
        # A subsequent request may land on any worker immediately after a PUT.
        rows = self.db.query(self.PK, sk_eq=self.SK, consistent_read=True)
        return self._from_item(rows[0]) if rows else None

    def patch_app_flags(self, changes: dict[str, Any], defaults: dict[str, Any]) -> AppFlags:
        """Update only the supplied fields. Never replace a concurrent writer's changes."""
        now = datetime.now(timezone.utc)
        updates = {**changes, "last_modified_at": now}
        try:
            item = self.db.update_item(self.PK, self.SK, updates)
        except ConditionFailedError:
            initial = AppFlags.model_validate({**defaults, **updates, "created_at": now})
            try:
                self.db.put_item(self._to_item(initial), overwrite=False)
                return initial
            except ConditionFailedError:
                # A second admin initialized the row first. Merge into that row.
                updates["last_modified_at"] = datetime.now(timezone.utc)
                item = self.db.update_item(self.PK, self.SK, updates)
        return self._from_item(item)

    def update_app_flags(self, flags: AppFlags) -> AppFlags:
        """Replace the singleton application flags row.

        Args:
            flags: Updated flags to persist.

        Returns:
            AppFlags: The persisted flags with refreshed ``last_modified_at``.

        Raises:
            ConditionFailedError: If the row does not exist.
            DatabaseError: If a DynamoDB operation fails.
        """
        flags.last_modified_at = datetime.now(timezone.utc)
        self.db.put_item(
            self._to_item(flags), condition=Attr(self.db.PK).exists()
        )
        return flags
