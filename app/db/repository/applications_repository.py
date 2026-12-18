"""Repository layer for application persistence in DynamoDB."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from boto3.dynamodb.conditions import Attr

from ..db import ConditionFailedError, Database
from ..models import Application, ApplicationStatus


class ApplicationsRepository:
    """Repository for managing ``Application`` records in DynamoDB.

    Uses the single-table item layout:
        - ``PK``: ``USER#<user_id>``
        - ``SK``: ``CYCLE#<cycle>#APPL#<application_id>``
        - ``domain``: ``DOMAIN#<domain_code>``
        - ``subdomain``: ``SUBDOMAIN#<subdomain_code>``
        - ``status``: ``accepted`` | ``rejected`` | ``in_progress``
        - ``GSI1PK``: ``CYCLE#<cycle>``
        - ``GSI1SK``: ``DOMAIN#<domain>#SUBDOMAIN#<subdomain>#STATUS#<STATUS>#USER#<user_id>#APPL#<application_id>``
        - ``GSI2PK``: ``CYCLE#<cycle>#STATUS#<STATUS>``
        - ``GSI2SK``: ``DOMAIN#<domain>#SUBDOMAIN#<subdomain>#USER#<user_id>#APPL#<application_id>``

    Attributes:
        db: Shared ``Database`` wrapper instance provided via dependency injection.

    Notes:
        This repository handles persistence and key/model conversion only.
        Business policies—such as locking domain and subdomain edits after
        the selection period ends—must be enforced by the service layer.
    """

    USER_PK_PREFIX = "USER#"
    CYCLE_SK_PREFIX = "CYCLE#"
    APPL_SK_SEGMENT = "#APPL#"
    DOMAIN_PREFIX = "DOMAIN#"
    SUBDOMAIN_PREFIX = "SUBDOMAIN#"
    GSI1_NAME = "GSI1"
    GSI2_NAME = "GSI2"
    GSI1_PK = "GSI1PK"
    GSI1_SK = "GSI1SK"
    GSI2_PK = "GSI2PK"
    GSI2_SK = "GSI2SK"

    def __init__(self, db: Database) -> None:
        """Initialize the repository with a ``Database`` dependency.

        Args:
            db: Shared DynamoDB ``Database`` instance.
        """
        self.db = db

    def _pk(self, user_id: str) -> str:
        """Build the DynamoDB partition key for a user's applications."""
        return f"{self.USER_PK_PREFIX}{user_id}"

    def _sk(self, cycle: int, application_id: str) -> str:
        """Build the DynamoDB sort key for an application."""
        return f"{self.CYCLE_SK_PREFIX}{cycle}{self.APPL_SK_SEGMENT}{application_id}"

    def _cycle_prefix(self, cycle: int | None = None) -> str:
        """Build a sort-key prefix for querying all cycles or one specific cycle."""
        if cycle is None:
            return self.CYCLE_SK_PREFIX
        return f"{self.CYCLE_SK_PREFIX}{cycle}{self.APPL_SK_SEGMENT}"

    def _gsi1_pk(self, cycle: int) -> str:
        """Build the GSI1 partition key for application discovery within a cycle."""
        return f"{self.CYCLE_SK_PREFIX}{cycle}"

    def _gsi1_sk(
        self,
        domain_code: str,
        subdomain_code: str,
        status: ApplicationStatus,
        user_id: str,
        application_id: str,
    ) -> str:
        """Build the GSI1 sort key encoding domain, subdomain, status, user, and application."""
        return (
            f"{self.DOMAIN_PREFIX}{domain_code}"
            f"#{self.SUBDOMAIN_PREFIX}{subdomain_code}"
            f"#STATUS#{status.value.upper()}"
            f"#{self.USER_PK_PREFIX}{user_id}"
            f"{self.APPL_SK_SEGMENT}{application_id}"
        )

    def _gsi2_pk(self, cycle: int, status: ApplicationStatus) -> str:
        """Build the GSI2 partition key for filtering cycle applications by status."""
        return f"{self.CYCLE_SK_PREFIX}{cycle}#STATUS#{status.value.upper()}"

    def _gsi2_sk(
        self,
        domain_code: str,
        subdomain_code: str,
        user_id: str,
        application_id: str,
    ) -> str:
        """Build the GSI2 sort key encoding domain, subdomain, user, and application."""
        return (
            f"{self.DOMAIN_PREFIX}{domain_code}"
            f"#{self.SUBDOMAIN_PREFIX}{subdomain_code}"
            f"#{self.USER_PK_PREFIX}{user_id}"
            f"{self.APPL_SK_SEGMENT}{application_id}"
        )

    def _gsi_attributes(self, application: Application) -> dict[str, str]:
        """Build all GSI key attributes derived from an ``Application`` model."""
        return {
            self.GSI1_PK: self._gsi1_pk(application.cycle),
            self.GSI1_SK: self._gsi1_sk(
                application.domain_code,
                application.subdomain_code,
                application.status,
                application.user_id,
                application.id,
            ),
            self.GSI2_PK: self._gsi2_pk(application.cycle, application.status),
            self.GSI2_SK: self._gsi2_sk(
                application.domain_code,
                application.subdomain_code,
                application.user_id,
                application.id,
            ),
        }

    def _to_item(self, application: Application) -> dict[str, Any]:
        """Convert an ``Application`` model into a DynamoDB item dictionary."""
        return {
            self.db.PK: self._pk(application.user_id),
            self.db.SK: self._sk(application.cycle, application.id),
            "domain": f"{self.DOMAIN_PREFIX}{application.domain_code}",
            "subdomain": f"{self.SUBDOMAIN_PREFIX}{application.subdomain_code}",
            "status": application.status.value,
            "created_at": application.created_at,
            "last_modified_at": application.last_modified_at,
            **self._gsi_attributes(application),
        }

    def _from_item(self, item: dict[str, Any]) -> Application:
        """Convert a raw DynamoDB item dictionary into an ``Application`` model.

        Args:
            item: Raw dictionary returned by ``Database`` operations.

        Returns:
            Application: Validated ``Application`` instance.

        Raises:
            ValueError: If keys or prefixed attributes do not match the expected schema.
        """
        pk = item[self.db.PK]
        sk = item[self.db.SK]
        if not isinstance(pk, str) or not pk.startswith(self.USER_PK_PREFIX):
            raise ValueError(f"Invalid application PK format: {pk!r}")
        if (
            not isinstance(sk, str)
            or not sk.startswith(self.CYCLE_SK_PREFIX)
            or self.APPL_SK_SEGMENT not in sk
        ):
            raise ValueError(f"Invalid application SK format: {sk!r}")

        cycle_str, app_id = sk.removeprefix(self.CYCLE_SK_PREFIX).split(
            self.APPL_SK_SEGMENT, 1
        )
        domain_raw = item["domain"]
        subdomain_raw = item["subdomain"]
        if not isinstance(domain_raw, str) or not domain_raw.startswith(
            self.DOMAIN_PREFIX
        ):
            raise ValueError(f"Invalid application domain format: {domain_raw!r}")
        if not isinstance(subdomain_raw, str) or not subdomain_raw.startswith(
            self.SUBDOMAIN_PREFIX
        ):
            raise ValueError(f"Invalid application subdomain format: {subdomain_raw!r}")

        return Application(
            id=app_id,
            user_id=pk.removeprefix(self.USER_PK_PREFIX),
            cycle=int(cycle_str),
            domain_code=domain_raw.removeprefix(self.DOMAIN_PREFIX),
            subdomain_code=subdomain_raw.removeprefix(self.SUBDOMAIN_PREFIX),
            status=ApplicationStatus(item["status"]),
            created_at=item["created_at"],
            last_modified_at=item["last_modified_at"],
        )

    def _ensure_unique_subdomain(
        self,
        user_id: str,
        cycle: int,
        subdomain_code: str,
        exclude_application_id: str | None = None,
    ) -> None:
        """Verify that a user has no other application for ``(cycle, subdomain_code)``.

        Raises:
            ValueError: If another application already exists for the same
                ``(user_id, cycle, subdomain_code)``.
        """
        # Use strongly consistent reads so rapid duplicate submissions cannot bypass the check.
        existing = self.db.query(
            pk=self._pk(user_id),
            sk_begins_with=self._cycle_prefix(cycle),
            filter_condition=Attr("subdomain").eq(
                f"{self.SUBDOMAIN_PREFIX}{subdomain_code}"
            ),
            consistent_read=True,
        )
        if exclude_application_id is not None:
            excluded_sk = self._sk(cycle, exclude_application_id)
            existing = [
                item for item in existing if item.get(self.db.SK) != excluded_sk
            ]

        if existing:
            raise ValueError(
                f"User {user_id!r} already has an application for subdomain "
                f"{subdomain_code!r} in cycle {cycle}"
            )

    def _get_existing_application(
        self,
        user_id: str,
        cycle: int,
        application_id: str,
    ) -> Application:
        """Fetch an existing application or raise ``ConditionFailedError`` if missing."""
        item = self.db.get_item(self._pk(user_id), self._sk(cycle, application_id))
        if item is None:
            raise ConditionFailedError("Condition check failed")
        return self._from_item(item)

    def _update_fields(
        self,
        user_id: str,
        cycle: int,
        application_id: str,
        updates: dict[str, Any],
    ) -> Application:
        """Apply validated attribute updates to an existing application record."""
        updated = self.db.update_item(
            self._pk(user_id),
            self._sk(cycle, application_id),
            updates,
            must_exist=True,
        )
        return self._from_item(updated)

    def create_application(
        self, application: Application, *, require_user: bool = False
    ) -> Application:
        """Persist a new application while enforcing uniqueness per ``(user_id, cycle, subdomain)``.

        The caller is responsible for assigning ``application.id`` prior to
        calling this method.

        Args:
            application: Validated ``Application`` model to insert.
            require_user: Verify the applicant's profile and protect it from
                concurrent deletion during authenticated submissions.

        Returns:
            Application: The persisted ``Application`` model.

        Raises:
            ValueError: If the user already has an application for the same
                ``(cycle, subdomain_code)``.
            ConditionFailedError: If an application with the same key already
                exists or a required user profile has been deleted.
            DatabaseError: If DynamoDB operations fail.
        """
        self._ensure_unique_subdomain(
            application.user_id,
            application.cycle,
            application.subdomain_code,
        )
        item = self._to_item(application)
        if require_user:
            # A pending profile deletion checks the revision it read before
            # looking for applications. Only one of the two writes can win.
            self.db.transact_write([
                {
                    "Update": {
                        "Key": {self.db.PK: self._pk(application.user_id), self.db.SK: "PROFILE"},
                        "UpdateExpression": "SET application_revision = :revision",
                        "ConditionExpression": "attribute_exists(PK)",
                        "ExpressionAttributeValues": {":revision": uuid4().hex},
                    }
                },
                {
                    "Put": {
                        "Item": item,
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
            ])
        else:
            self.db.put_item(item, overwrite=False)
        return application

    def get_application(
        self,
        user_id: str,
        cycle: int,
        application_id: str,
    ) -> Application | None:
        """Retrieve a single application by its composite primary key.

        Args:
            user_id: Identifier of the applicant (without ``USER#`` prefix).
            cycle: Enrollment cycle year (e.g., ``2026``).
            application_id: Unique application identifier (without ``APPL#`` prefix).

        Returns:
            Application | None: The matching ``Application`` model, or ``None``
            if not found.

        Raises:
            DatabaseError: If the DynamoDB ``GetItem`` operation fails.
            ValueError: If the stored item has an invalid format.
        """
        item = self.db.get_item(
            self._pk(user_id),
            self._sk(cycle, application_id),
        )
        return self._from_item(item) if item is not None else None

    def get_application_by_id(self, cycle: int, application_id: str) -> Application | None:
        """Locate the owner via the cycle index, then read the current base record.

        Legacy application identifiers may have been supplied by hand. Avoid
        picking an arbitrary user if an identifier is ambiguous in this cycle.
        """
        sk = self._sk(cycle, application_id)
        matches = self.db.query(
            self._gsi1_pk(cycle),
            index_name=self.GSI1_NAME,
            filter_condition=Attr(self.db.SK).eq(sk),
        )
        if not matches:
            return None
        if len(matches) != 1:
            raise ConditionFailedError("ambiguous_application_id")
        records = self.db.query(matches[0][self.db.PK], sk_eq=sk, consistent_read=True)
        return self._from_item(records[0]) if records else None

    def has_applications_for_user(self, user_id: str) -> bool:
        """Check for applications across all cycles before deleting a profile."""
        return bool(self.db.query(
            self._pk(user_id),
            sk_begins_with=self._cycle_prefix(),
            limit=1,
            consistent_read=True,
        ))

    def get_applications_from_user(
        self,
        user_id: str,
        cycle: int | None = None,
    ) -> list[Application]:
        """Retrieve all applications for a user, optionally filtered by cycle (Access Pattern UAP2).

        Args:
            user_id: Identifier of the user.
            cycle: Optional enrollment cycle year to narrow the query.

        Returns:
            list[Application]: List of matching applications (empty list if none).

        Raises:
            DatabaseError: If the DynamoDB ``Query`` operation fails.
            ValueError: If any stored item has an invalid format.
        """
        items = self.db.query(
            pk=self._pk(user_id),
            sk_begins_with=self._cycle_prefix(cycle),
        )
        return [self._from_item(item) for item in items]

    def mark_activity_started(self, user_id: str, cycle: int, application_id: str) -> None:
        """Permanently lock withdrawal before a round operation writes activity.

        The conditional update competes with withdrawal's conditional delete
        on the same application record. If withdrawal wins, this update cannot
        recreate the application or allow the round operation to proceed.

        Raises:
            ConditionFailedError: If the application is missing or no longer
                in progress.
            DatabaseError: If the DynamoDB update fails.
        """
        self.db.update_item(
            self._pk(user_id),
            self._sk(cycle, application_id),
            {"withdrawal_locked": True},
            must_exist=True,
            condition=Attr("status").eq(ApplicationStatus.IN_PROGRESS.value),
        )

    def has_round_activity(self, application: Application) -> bool:
        """Check base-table records for activity that prohibits withdrawal.

        Checks all configured rounds, including draft and closed rounds.
        Strongly consistent queries avoid relying on GSI propagation or the
        public results publication flag. Round records must remain configured
        while their activity records are retained.

        Returns:
            bool: Whether a start lock, attempt, response, or result exists.

        Raises:
            DatabaseError: If a DynamoDB query fails.
        """
        records = self.db.query(
            self._pk(application.user_id),
            sk_eq=self._sk(application.cycle, application.id),
            consistent_read=True,
        )
        if records and records[0].get("withdrawal_locked"):
            return True
        rounds = self.db.query(
            f"CYCLE#{application.cycle}",
            sk_begins_with="ROUND#",
            consistent_read=True,
        )
        for round_item in rounds:
            number = int(round_item[self.db.SK].removeprefix("ROUND#"))
            round_pk = f"CYCLE#{application.cycle}#ROUND#{number:02d}"
            # This partition contains ATTEMPT and RESPONSE#<question_id> items.
            if self.db.query(
                f"{round_pk}#APPL#{application.id}", limit=1, consistent_read=True
            ):
                return True
            if self.db.query(
                round_pk,
                sk_eq=f"RESULT#{application.id}",
                consistent_read=True,
            ):
                return True
        return False

    def delete_unstarted_application(self, application: Application) -> None:
        """Delete a previously checked application, provided it is unchanged.

        The service must check the selection window and existing round activity
        first. The condition rejects a concurrent status change, edit, or round
        start. Deleting the base item also removes its application GSI entries.

        Args:
            application: Owned application snapshot checked by the service.

        Raises:
            ConditionFailedError: If the record was removed, changed, finalized,
                or locked by a concurrent round operation.
            DatabaseError: If the DynamoDB delete fails.
        """
        self.db.delete_item(
            self._pk(application.user_id),
            self._sk(application.cycle, application.id),
            condition=(
                Attr("status").eq(ApplicationStatus.IN_PROGRESS.value)
                & Attr("withdrawal_locked").not_exists()
                & Attr("created_at").eq(self.db.to_dynamo(application.created_at))
                & Attr("last_modified_at").eq(self.db.to_dynamo(application.last_modified_at))
            ),
        )

    def get_applications_by_cycle(self, cycle: int) -> list[Application]:
        """Retrieve all applications in a given enrollment cycle via ``GSI1`` (Access Pattern AAP2).

        Args:
            cycle: Enrollment cycle year.

        Returns:
            list[Application]: All applications found for the cycle.

        Raises:
            DatabaseError: If the DynamoDB ``Query`` operation fails.
            ValueError: If any stored item has an invalid format.
        """
        items = self.db.query(
            pk=self._gsi1_pk(cycle),
            index_name=self.GSI1_NAME,
        )
        return [self._from_item(item) for item in items]

    def get_applications_by_domain(
        self,
        cycle: int,
        domain_code: str | None = None,
        subdomain_code: str | None = None,
    ) -> list[Application]:
        """Retrieve applications in a cycle by domain and/or subdomain via ``GSI1`` (Access Pattern AAP3).

        Args:
            cycle: Enrollment cycle year.
            domain_code: Optional parent domain code (e.g., ``"TECH"``).
            subdomain_code: Optional subdomain code (e.g., ``"CC"``).

        Returns:
            list[Application]: Matching applications in the cycle.

        Raises:
            ValueError: If neither ``domain_code`` nor ``subdomain_code`` is
                provided, or if a supplied code is empty.
            DatabaseError: If the DynamoDB ``Query`` operation fails.

        Notes:
            When ``domain_code`` is supplied, queries ``GSI1`` with a
            ``GSI1SK`` prefix. When only ``subdomain_code`` is supplied,
            queries ``GSI1PK = CYCLE#<cycle>`` with a filter expression on
            ``subdomain``.
        """
        if domain_code is None and subdomain_code is None:
            raise ValueError(
                "At least one of domain_code or subdomain_code must be provided"
            )

        cleaned_domain: str | None = None
        if domain_code is not None:
            cleaned_domain = domain_code.strip()
            if not cleaned_domain:
                raise ValueError("domain_code cannot be empty")

        cleaned_subdomain: str | None = None
        if subdomain_code is not None:
            cleaned_subdomain = subdomain_code.strip()
            if not cleaned_subdomain:
                raise ValueError("subdomain_code cannot be empty")

        if cleaned_domain is not None:
            # Trailing delimiters prevent prefix matches across codes like TECH vs TECH_AI or CC vs CC2.
            if cleaned_subdomain is not None:
                sk_prefix = (
                    f"{self.DOMAIN_PREFIX}{cleaned_domain}"
                    f"#{self.SUBDOMAIN_PREFIX}{cleaned_subdomain}#STATUS#"
                )
            else:
                sk_prefix = f"{self.DOMAIN_PREFIX}{cleaned_domain}#{self.SUBDOMAIN_PREFIX}"
            items = self.db.query(
                pk=self._gsi1_pk(cycle),
                sk_begins_with=sk_prefix,
                index_name=self.GSI1_NAME,
            )
        else:
            items = self.db.query(
                pk=self._gsi1_pk(cycle),
                filter_condition=Attr("subdomain").eq(
                    f"{self.SUBDOMAIN_PREFIX}{cleaned_subdomain}"
                ),
                index_name=self.GSI1_NAME,
            )

        return [self._from_item(item) for item in items]

    def get_applications_by_status(
        self,
        cycle: int,
        status: ApplicationStatus,
    ) -> list[Application]:
        """Retrieve applications in a cycle filtered by status via ``GSI2`` (Access Pattern AAP4).

        Args:
            cycle: Enrollment cycle year.
            status: Target ``ApplicationStatus`` value.

        Returns:
            list[Application]: Matching applications in the cycle.

        Raises:
            ValueError: If ``status`` is not a valid ``ApplicationStatus`` or
                any stored item has an invalid format.
            DatabaseError: If the DynamoDB ``Query`` operation fails.
        """
        status_enum = ApplicationStatus(status)
        items = self.db.query(
            pk=self._gsi2_pk(cycle, status_enum),
            index_name=self.GSI2_NAME,
        )
        return [self._from_item(item) for item in items]

    def update_application_selection(
        self,
        user_id: str,
        cycle: int,
        application_id: str,
        domain_code: str | None = None,
        subdomain_code: str | None = None,
    ) -> Application:
        """Update the domain and/or subdomain selection on an existing application.

        Reads the current record first so ``GSI1SK`` and ``GSI2SK`` (which
        combine domain, subdomain, and status) stay synchronized on partial updates.

        Args:
            user_id: Identifier of the applicant.
            cycle: Enrollment cycle year.
            application_id: Identifier of the application to update.
            domain_code: Optional new domain code.
            subdomain_code: Optional new subdomain code.

        Returns:
            Application: Updated ``Application`` model.

        Raises:
            ValueError: If neither field is provided, validation fails, or the
                user already has another application for the target
                ``(cycle, subdomain_code)``.
            ConditionFailedError: If the application does not exist.
            DatabaseError: If DynamoDB operations fail.

        Notes:
            Domain and subdomain selections are only editable during the
            designated selection period. The service layer must enforce the
            selection-period lock before calling this method.
        """
        if domain_code is None and subdomain_code is None:
            raise ValueError(
                "At least one of domain_code or subdomain_code must be provided"
            )
        if domain_code is not None and not domain_code.strip():
            raise ValueError("domain_code cannot be empty")
        if subdomain_code is not None and not subdomain_code.strip():
            raise ValueError("subdomain_code cannot be empty")

        current = self._get_existing_application(user_id, cycle, application_id)
        updated_app = Application(
            id=current.id,
            user_id=current.user_id,
            cycle=current.cycle,
            domain_code=domain_code if domain_code is not None else current.domain_code,
            subdomain_code=(
                subdomain_code if subdomain_code is not None else current.subdomain_code
            ),
            status=current.status,
            created_at=current.created_at,
            last_modified_at=datetime.now(timezone.utc),
        )

        if subdomain_code is not None:
            self._ensure_unique_subdomain(
                user_id,
                cycle,
                updated_app.subdomain_code,
                exclude_application_id=application_id,
            )

        updates: dict[str, Any] = {
            "last_modified_at": updated_app.last_modified_at,
            **self._gsi_attributes(updated_app),
        }
        if domain_code is not None:
            updates["domain"] = f"{self.DOMAIN_PREFIX}{updated_app.domain_code}"
        if subdomain_code is not None:
            updates["subdomain"] = f"{self.SUBDOMAIN_PREFIX}{updated_app.subdomain_code}"

        return self._update_fields(user_id, cycle, application_id, updates)

    def update_application_status(
        self,
        user_id: str,
        cycle: int,
        application_id: str,
        status: ApplicationStatus,
    ) -> Application:
        """Update only the status of an existing application.

        Reads the current record first so ``GSI1SK``, ``GSI2PK``, and
        ``GSI2SK`` stay synchronized with the existing domain and subdomain.
        Kept separate from ``update_application_selection()`` so status
        transitions (e.g., accepting or rejecting applicants) remain
        independent of the selection-period lock.

        Args:
            user_id: Identifier of the applicant.
            cycle: Enrollment cycle year.
            application_id: Identifier of the application to update.
            status: New ``ApplicationStatus`` value.

        Returns:
            Application: Updated ``Application`` model.

        Raises:
            ValueError: If ``status`` is not a valid ``ApplicationStatus``.
            ConditionFailedError: If the application does not exist.
            DatabaseError: If the DynamoDB operations fail.
        """
        status_enum = ApplicationStatus(status)
        current = self._get_existing_application(user_id, cycle, application_id)
        updated_app = Application(
            id=current.id,
            user_id=current.user_id,
            cycle=current.cycle,
            domain_code=current.domain_code,
            subdomain_code=current.subdomain_code,
            status=status_enum,
            created_at=current.created_at,
            last_modified_at=datetime.now(timezone.utc),
        )

        return self._update_fields(
            user_id,
            cycle,
            application_id,
            {
                "status": updated_app.status.value,
                "last_modified_at": updated_app.last_modified_at,
                **self._gsi_attributes(updated_app),
            },
        )

    def override_status(
        self, current: Application, status: ApplicationStatus, admin_id: str
    ) -> Application:
        """Atomically update the decision, both indexes and an immutable audit entry.

        Update only fields affected by the decision so an existing withdrawal
        lock survives. Reject concurrent edits and withdrawal/recreation races.
        """
        if current.status == status:
            return current
        now = datetime.now(timezone.utc)
        updated = current.model_copy(update={"status": status, "last_modified_at": now})
        indexes = self._gsi_attributes(updated)
        sk = self._sk(current.cycle, current.id)
        self.db.transact_write([
            {
                "Update": {
                    "Key": {self.db.PK: self._pk(current.user_id), self.db.SK: sk},
                    "UpdateExpression": (
                        "SET #status = :status, last_modified_at = :now, "
                        "GSI1SK = :gsi1sk, GSI2PK = :gsi2pk"
                    ),
                    "ConditionExpression": (
                        "#status = :previous AND created_at = :created "
                        "AND last_modified_at = :modified"
                    ),
                    "ExpressionAttributeNames": {"#status": "status"},
                    "ExpressionAttributeValues": {
                        ":previous": current.status.value,
                        ":created": current.created_at,
                        ":modified": current.last_modified_at,
                        ":status": status.value,
                        ":now": now,
                        ":gsi1sk": indexes[self.GSI1_SK],
                        ":gsi2pk": indexes[self.GSI2_PK],
                    },
                },
            },
            {
                "Put": {
                    "Item": {
                        self.db.PK: sk,
                        self.db.SK: f"STATUS#{now.isoformat()}#{uuid4().hex}",
                        "user_id": current.user_id,
                        "admin_id": admin_id,
                        "from_status": current.status.value,
                        "to_status": status.value,
                        "changed_at": now,
                    },
                    "ConditionExpression": "attribute_not_exists(PK)",
                },
            },
        ])
        return updated
