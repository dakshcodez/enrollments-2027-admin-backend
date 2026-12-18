"""Repository layer for user profile persistence in DynamoDB."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from typing import Any

from boto3.dynamodb.conditions import Attr

from ..db import Database
from ..models import User


class UsersRepository:
    """Repository for managing ``User`` records in DynamoDB.

    Uses the single-table item layout:
        - ``PK``: ``USER#<user_id>``
        - ``SK``: ``PROFILE``
        - ``GSI5PK``: ``FIREBASE#<firebase_uid>`` (sparse; set when ``firebase_uid`` is present)
        - ``GSI5SK``: ``PROFILE``

    Attributes:
        db: Shared ``Database`` wrapper instance provided via dependency injection.
    """

    PK_PREFIX = "USER#"
    PROFILE_SK = "PROFILE"
    GSI5_NAME = "GSI5"
    GSI5_PK = "GSI5PK"
    GSI5_SK = "GSI5SK"
    FIREBASE_PREFIX = "FIREBASE#"

    def __init__(self, db: Database) -> None:
        """Initialize the repository with a ``Database`` dependency.

        Args:
            db: Shared DynamoDB ``Database`` instance.
        """
        self.db = db

    def _pk(self, user_id: str) -> str:
        """Build the DynamoDB partition key for a user ID."""
        return f"{self.PK_PREFIX}{user_id}"

    @classmethod
    def _gsi5_pk(cls, firebase_uid: str) -> str:
        """Build the GSI5 partition key for a Firebase UID."""
        clean_uid = firebase_uid.strip()
        if not clean_uid:
            raise ValueError("firebase_uid cannot be empty")
        return f"{cls.FIREBASE_PREFIX}{clean_uid}"

    def _to_item(self, user: User) -> dict[str, Any]:
        """Convert a ``User`` model into a DynamoDB item dictionary."""
        item: dict[str, Any] = {
            self.db.PK: self._pk(user.id),
            self.db.SK: self.PROFILE_SK,
            "username": user.username,
            "name": user.name,
            "reg_no": user.reg_no,
            "email": str(user.email),
            "mobile_no": user.mobile_no,
            "firebase_uid": user.firebase_uid,
            "created_at": user.created_at,
            "last_modified_at": user.last_modified_at,
        }
        # Sparse GSI5: omit string index keys when firebase_uid is None/empty so DynamoDB accepts preloaded users.
        if user.firebase_uid:
            item[self.GSI5_PK] = self._gsi5_pk(user.firebase_uid)
            item[self.GSI5_SK] = self.PROFILE_SK
        return item

    def _from_item(self, item: dict[str, Any]) -> User:
        """Convert a raw DynamoDB item dictionary into a validated ``User`` model.

        Args:
            item: Raw dictionary returned by ``Database`` operations.

        Returns:
            User: Validated ``User`` instance.

        Raises:
            ValueError: If the item's ``PK`` does not match ``USER#<id>`` or
                attribute validation fails.
        """
        pk = item[self.db.PK]
        if not isinstance(pk, str) or not pk.startswith(self.PK_PREFIX):
            raise ValueError(f"Invalid user PK format: {pk!r}")

        return User(
            id=pk.removeprefix(self.PK_PREFIX),
            username=item.get("username"),
            name=item["name"],
            reg_no=item["reg_no"],
            email=item["email"],
            mobile_no=item.get("mobile_no"),
            firebase_uid=item.get("firebase_uid"),
            created_at=item["created_at"],
            last_modified_at=item["last_modified_at"],
        )

    def _identity_writes(
        self, user: User, *, release: bool = False, keep: User | None = None
    ) -> list[dict]:
        """Reserve unique identities or release reservations owned by this profile.

        Unreserved preloaded profiles are supported. Keys are digests to keep
        email and registration numbers out of table keys and request traces.
        """
        writes = []
        for field in ("reg_no", "email"):
            value = getattr(user, field).casefold()
            if keep is not None and getattr(keep, field).casefold() == value:
                continue
            digest = sha256(value.encode()).hexdigest()
            key = {self.db.PK: f"UNIQUE#USER#{field}#{digest}", self.db.SK: "OWNER"}
            condition = {
                "ConditionExpression": "attribute_not_exists(PK) OR user_id = :id",
                "ExpressionAttributeValues": {":id": user.id},
            }
            if release:
                writes.append({"Delete": {"Key": key, **condition}})
            else:
                writes.append({"Put": {"Item": {**key, "user_id": user.id}, **condition}})
        return writes

    def create_user(self, user: User, *, reserve_identity: bool = False) -> User:
        """Persist a new user profile without overwriting an existing user.

        The caller is responsible for assigning ``user.id`` prior to calling
        this method.

        Args:
            user: Validated ``User`` model to insert.

        Returns:
            User: The persisted ``User`` model.

        Raises:
            ConditionFailedError: If a profile with the same ``user.id`` already exists.
            DatabaseError: If the DynamoDB ``PutItem`` operation fails.
        """
        now = datetime.now(timezone.utc)
        user.created_at = now
        user.last_modified_at = now

        item = self._to_item(user)
        if reserve_identity:
            self.db.transact_write([
                {"Put": {"Item": item, "ConditionExpression": "attribute_not_exists(PK)"}},
                *self._identity_writes(user),
            ])
        else:
            self.db.put_item(item, overwrite=False)
        return user

    def get_users(self) -> list[User]:
        """Return profiles only, skipping other items in each user partition."""
        items = self.db.scan(
            Attr(self.db.PK).begins_with(self.PK_PREFIX) & Attr(self.db.SK).eq(self.PROFILE_SK)
        )
        return [self._from_item(item) for item in items]

    def get_users_by_ids(self, user_ids: set[str]) -> dict[str, User]:
        """Load profiles for a set of applications in batches."""
        items = self.db.batch_get((self._pk(uid), self.PROFILE_SK) for uid in user_ids)
        users = (self._from_item(item) for item in items)
        return {user.id: user for user in users}

    def get_user_with_revision(self, user_id: str) -> tuple[User | None, str | None]:
        """Read the profile version and application revision together."""
        item = self.db.get_item(self._pk(user_id), self.PROFILE_SK)
        if item is None:
            return None, None
        return self._from_item(item), item.get("application_revision")

    def get_user(self, user_id: str) -> User | None:
        """Retrieve a user profile by user ID (Access Pattern UAP1).

        Args:
            user_id: Unique user identifier (without the ``USER#`` prefix).

        Returns:
            User | None: The matching ``User`` model, or ``None`` if not found.

        Raises:
            DatabaseError: If the DynamoDB ``GetItem`` operation fails.
            ValueError: If the stored item has an invalid format.
        """
        return self.get_user_with_revision(user_id)[0]

    def update_profile(self, current: User, updated: User) -> None:
        """Apply an admin edit without replacing authentication or application fields."""
        update = {
            "Key": {self.db.PK: self._pk(current.id), self.db.SK: self.PROFILE_SK},
            "ConditionExpression": "last_modified_at = :version",
            "UpdateExpression": (
                "SET #name = :name, reg_no = :reg_no, email = :email, "
                "mobile_no = :mobile_no, last_modified_at = :modified"
            ),
            "ExpressionAttributeNames": {"#name": "name"},
            "ExpressionAttributeValues": {
                ":version": current.last_modified_at,
                ":name": updated.name,
                ":reg_no": updated.reg_no,
                ":email": str(updated.email),
                ":mobile_no": updated.mobile_no,
                ":modified": updated.last_modified_at,
            },
        }
        self.db.transact_write([
            {"Update": update},
            *self._identity_writes(current, release=True, keep=updated),
            *self._identity_writes(updated, keep=current),
        ])

    def delete_profile(self, user: User, revision: str | None) -> None:
        """Delete only if neither the profile nor its applications have changed."""
        condition = "last_modified_at = :version AND "
        values: dict[str, Any] = {":version": user.last_modified_at}
        if revision is None:
            condition += "attribute_not_exists(application_revision)"
        else:
            condition += "application_revision = :revision"
            values[":revision"] = revision
        delete = {
            "Key": {self.db.PK: self._pk(user.id), self.db.SK: self.PROFILE_SK},
            "ConditionExpression": condition,
            "ExpressionAttributeValues": values,
        }
        self.db.transact_write([
            {"Delete": delete},
            *self._identity_writes(user, release=True),
        ])

    def get_user_by_firebase_uid(self, firebase_uid: str) -> User | None:
        """Retrieve a user profile by its Firebase authentication UID via ``GSI5``.

        Args:
            firebase_uid: Firebase UID associated with the user.

        Returns:
            User | None: The matching ``User`` model, or ``None`` if not found.

        Raises:
            ValueError: If ``firebase_uid`` is empty or the stored item has an invalid format.
            DatabaseError: If the DynamoDB ``Query`` operation fails.
        """
        items = self.db.query(
            self._gsi5_pk(firebase_uid),
            sk_eq=self.PROFILE_SK,
            limit=1,
            index_name=self.GSI5_NAME,
        )
        return self._from_item(items[0]) if items else None

    def update_user(self, user_id: str, updates: dict[str, Any]) -> User:
        """Update fields on an existing pre-loaded profile."""
        updates["last_modified_at"] = datetime.now(timezone.utc)
        self.db.update_item(
            self._pk(user_id),
            self.PROFILE_SK,
            updates,
            must_exist=True,
        )
        return self.get_user(user_id)

