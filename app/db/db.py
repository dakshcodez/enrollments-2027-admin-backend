import os
from typing import Optional, Iterable, Any
from decimal import Decimal
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Attr, ConditionBase, Key
from botocore.exceptions import BotoCoreError, ClientError


class DatabaseError(Exception):
    """Raised when any unexpected DynamoDB operation error occurs."""


class ConditionFailedError(Exception):
    """Raised when a conditional DynamoDB write operation fails."""


class Database:
    DATETIME_PREFIX = "__dt__"

    def __init__(self) -> None:
        """Initialize the DynamoDB connection.

        Initializes a boto3 DynamoDB resource using environment variable configuration and creates a reference to the configured table

        Environment Variables:
            DYNAMODB_TABLE_NAME: Name of the DynamoDB table
            AWS_REGION: AWS region in which table is hosted
            DYNAMODB_ENDPOINT_URL: Custom endpoint URL for DynamoDB (useful for local testing)
        """
        self.PK = "PK"
        self.SK = "SK"
        self.table_name = os.getenv("DYNAMODB_TABLE_NAME")
        self.resource = boto3.resource(
            "dynamodb",
            region_name=os.getenv("AWS_REGION"),
            endpoint_url=os.getenv("DYNAMODB_ENDPOINT_URL"),
        )
        self.table = self.resource.Table(self.table_name)

    def check_connection(self) -> None:
        """Raise ``DatabaseError`` if the configured DynamoDB table is unreachable."""
        try:
            self.table.load()
        except (BotoCoreError, ClientError) as e:
            raise DatabaseError(str(e)) from e

    def get_item(self, pk: str, sk: str) -> Optional[dict]:
        """Retrieves a single item using its partition and sort key.

        Performs a GetItem operation in the configured DynamoDB table

        Args:
            pk: Partition key of the item.
            sk: Sort key of the item.

        Returns:
            Optional[dict]: The retrieved item as a Python dictionary,
            or None if the item does not exist.

        Raises:
            DatabaseError: If the DynamoDB operation fails.
        """
        try:
            resp = self.table.get_item(Key={self.PK: pk, self.SK: sk})
        except (BotoCoreError, ClientError) as e:
            raise DatabaseError(str(e)) from e

        item = resp.get("Item")
        return self.from_dynamo(item) if item else None

    def query_page(
        self,
        pk: str,
        sk_eq: Optional[str] = None,
        sk_begins_with: Optional[str] = None,
        sk_between: Optional[tuple[str, str]] = None,
        filter_condition: Optional[ConditionBase] = None,
        limit: Optional[int] = None,
        scan_forward: bool = True,
        consistent_read: bool = False,
        exclusive_start_key: Optional[dict] = None,
        index_name: Optional[str] = None,
        pk_name: Optional[str] = None,
        sk_name: Optional[str] = None,
    ) -> tuple[list[dict], Optional[dict]]:
        """Retrieves a single page of items matching a partition key.

        Performs a DynamoDB Query operation using supplied PK and optional SK conditions
        on either the base table or a Global Secondary Index (GSI).

        Only one SK condition is handled at a time.

        Args:
            pk: Partition key value used to query the table or index.

            sk_eq: Optional exact sort key value to match.

            sk_begins_with: Optional sort key prefix used to match items
                whose sort keys begin with the specified value.

            sk_between: Optional tuple containing the lower and upper
                sort key boundaries (inclusive).

            filter_condition: Optional DynamoDB FilterExpression applied
                to the queried items.

            limit: Maximum number of items DynamoDB evaluates in this
                query request. This is not necessarily the number of
                items returned when a filter expression is applied.

            scan_forward: Determines the sort order of returned items.
                True sorts in ascending order; False sorts in descending
                order.

            consistent_read: Whether to use strongly consistent reads.
                Strongly consistent reads are supported for tables and
                local secondary indexes, but not global secondary indexes.

            exclusive_start_key: Optional pagination key indicating
                where the query should resume.

            index_name: Optional Global Secondary Index name (e.g., ``"GSI1"``).
                When provided, ``pk_name`` defaults to ``"<index_name>PK"`` and
                ``sk_name`` defaults to ``"<index_name>SK"``.

            pk_name: Optional partition key attribute name override. Defaults
                to ``self.PK`` on the base table or ``"<index_name>PK"`` on a GSI.

            sk_name: Optional sort key attribute name override. Defaults to
                ``self.SK`` on the base table or ``"<index_name>SK"`` on a GSI.

        Returns:
            tuple[list[dict], Optional[dict]]:
                - A list of retrieved items.
                - The LastEvaluatedKey for retrieving the next page,
                  or None if no additional page exists.

        Raises:
            ValueError: If more than one sort key condition is provided, or
                if ``consistent_read=True`` is requested on a GSI.
            DatabaseError: If the DynamoDB query operation fails.

        Notes:
            This method retrieves only one page. Use query() when all
            matching items need to be retrieved automatically.
        """
        if sum(x is not None for x in (sk_eq, sk_begins_with, sk_between)) > 1:
            raise ValueError("Use only one of sk_eq / sk_begins_with / sk_between")

        if index_name is not None and consistent_read:
            raise ValueError("Strongly consistent reads are not supported on GSIs")

        pk_attr = pk_name or (f"{index_name}PK" if index_name else self.PK)
        sk_attr = sk_name or (f"{index_name}SK" if index_name else self.SK)

        key_cond = Key(pk_attr).eq(pk)

        if sk_eq is not None:
            key_cond &= Key(sk_attr).eq(sk_eq)
        elif sk_begins_with is not None:
            key_cond &= Key(sk_attr).begins_with(sk_begins_with)
        elif sk_between is not None:
            key_cond &= Key(sk_attr).between(*sk_between)

        kwargs: dict[str, Any] = {
            "KeyConditionExpression": key_cond,
            "ScanIndexForward": scan_forward,
        }

        if index_name is not None:
            kwargs["IndexName"] = index_name
        else:
            kwargs["ConsistentRead"] = consistent_read

        if filter_condition is not None:
            kwargs["FilterExpression"] = filter_condition

        if limit is not None:
            kwargs["Limit"] = limit

        if exclusive_start_key:
            kwargs["ExclusiveStartKey"] = exclusive_start_key

        try:
            resp = self.table.query(**kwargs)
        except (BotoCoreError, ClientError) as e:
            raise DatabaseError(str(e)) from e

        return self.from_dynamo(resp.get("Items", [])), resp.get("LastEvaluatedKey")

    def query(
        self,
        pk: str,
        sk_eq: Optional[str] = None,
        sk_begins_with: Optional[str] = None,
        sk_between: Optional[tuple[str, str]] = None,
        filter_condition: Optional[ConditionBase] = None,
        limit: Optional[int] = None,
        scan_forward: bool = True,
        consistent_read: bool = False,
        index_name: Optional[str] = None,
        pk_name: Optional[str] = None,
        sk_name: Optional[str] = None,
    ) -> list[dict]:
        """Retrieves matching items across multiple DynamoDB query pages.

        Executes paginated DynamoDB Query operations until all matching 
        items have been retrieved or the specified result limit is reached

        Args:
            pk: Partition key value used to query the table or index.

            sk_eq: Optional exact sort key value to match.

            sk_begins_with: Optional sort key prefix used to match items.

            sk_between: Optional tuple containing the inclusive lower
                and upper sort key boundaries.

            filter_condition: Optional DynamoDB FilterExpression applied
                to queried items.

            limit: Maximum number of matching items to return.
                None retrieves all matching items.

            scan_forward: Determines the sort order of returned items.
                True sorts in ascending order; False sorts in descending
                order.

            consistent_read: Whether to use strongly consistent reads.
                Strongly consistent reads are not supported on global
                secondary indexes.

            index_name: Optional Global Secondary Index name (e.g., ``"GSI1"``).

            pk_name: Optional partition key attribute name override.

            sk_name: Optional sort key attribute name override.

        Returns:
            list[dict]: A list containing the matching DynamoDB items.

        Raises:
            ValueError: If the limit is negative, multiple sort key
                conditions are provided, or ``consistent_read=True`` is
                used with a GSI.
            DatabaseError: If a DynamoDB query operation fails.

        Notes:
            Unlike query_page(), this method automatically handles 
            pagination internally.
        """
        if limit is not None and limit < 0:
            raise ValueError("limit should be a positive number")

        if limit == 0:
            return []

        items: list[dict] = []
        start_key: Optional[dict] = None

        while True:
            remaining = None if limit is None else limit - len(items)
            page, start_key = self.query_page(
                pk,
                sk_eq=sk_eq,
                sk_begins_with=sk_begins_with,
                sk_between=sk_between,
                filter_condition=filter_condition,
                limit=remaining,
                scan_forward=scan_forward,
                consistent_read=consistent_read,
                exclusive_start_key=start_key,
                index_name=index_name,
                pk_name=pk_name,
                sk_name=sk_name,
            )
            items.extend(page)

            if limit is not None and len(items) >= limit:
                return items[:limit]
            if not start_key:
                return items

    def scan(
        self,
        filter_condition: Optional[ConditionBase] = None,
        limit: Optional[int] = None,
    ) -> list[dict]:
        """Retrieves items from the DynamoDB table using Scan operation.

        Performs paginated Scan operations to retrieve items from the entire 
        table, optionally applying a filter expression.

        Args:
            filter_condition: Optional DynamoDB FilterExpression used
                to filter the scanned items.

            limit: Maximum number of matching items to return.
                None retrieves all matching items.

        Returns:
            list[dict]: A list containing the retrieved DynamoDB items.

        Raises:
            ValueError: If the specified limit is negative.
            DatabaseError: If a DynamoDB scan operation fails.

        Notes:
            DynamoDB Scan evaluates items across the table rather than 
            using partition key-based retrieval.
            Filter expressions are applied after DynamoDB evaluates items. 
            Therefore, fewer items may be returned than evaluated.
        """
        if limit is not None and limit < 0:
            raise ValueError("limit should be a positive number")

        if limit == 0:
            return []

        items: list[dict] = []
        start_key: Optional[dict] = None

        while True:
            kwargs: dict[str, Any] = {}

            if filter_condition is not None:
                kwargs["FilterExpression"] = filter_condition

            if start_key:
                kwargs["ExclusiveStartKey"] = start_key

            try:
                resp = self.table.scan(**kwargs)
            except (BotoCoreError, ClientError) as e:
                raise DatabaseError(str(e)) from e

            items.extend(self.from_dynamo(resp.get("Items", [])))
            start_key = resp.get("LastEvaluatedKey")

            if limit is not None and len(items) >= limit:
                return items[:limit]
            if not start_key:
                return items

    def batch_get(self, keys: Iterable[tuple[str, str]]) -> list[dict]:
        """Retrieve multiple items using their PK and SKs.

        Executes DynamoDB BatchGetItem operation in chunks of upto 100 keys per request

        Args:
            keys: An iterable of (partition_key, sort_key) tuples
                identifying the items to retrieve.

        Returns:
            list[dict]: A list containing the retrieved items.
                Items that do not exist are omitted from the result.

        Raises:
            DatabaseError: If a DynamoDB batch retrieval operation fails
                or unprocessed keys remain after the configured retries.
        """
        keys = list(dict.fromkeys(keys))
        results: list[dict] = []

        for i in range(0, len(keys), 100):
            chunk = [{self.PK: pk, self.SK: sk} for pk, sk in keys[i : i + 100]]

            request = {self.table_name: {"Keys": chunk}}

            for _ in range(5):
                try:
                    resp = self.resource.batch_get_item(RequestItems=request)
                except (BotoCoreError, ClientError) as e:
                    raise DatabaseError(str(e)) from e

                results.extend(resp.get("Responses", {}).get(self.table_name, []))
                request = resp.get("UnprocessedKeys") or {}
                if not request:
                    break
            else:
                raise DatabaseError("BatchGetItem left unprocessed keys")

        return self.from_dynamo(results)

    def transact_write(self, actions: list[dict]) -> None:
        """Execute conditional changes together on this table or commit none."""
        writes = []
        for action in actions:
            [(operation, params)] = action.items()
            writes.append({operation: {**params, "TableName": self.table_name}})
        try:
            self.table.meta.client.transact_write_items(TransactItems=self.to_dynamo(writes))
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            reasons = exc.response.get("CancellationReasons", [])
            if code == "TransactionConflictException" or (
                code == "TransactionCanceledException"
                and any(r.get("Code") in {"ConditionalCheckFailed", "TransactionConflict"} for r in reasons)
            ):
                raise ConditionFailedError("Transaction conflict") from exc
            raise DatabaseError(str(exc)) from exc
        except BotoCoreError as exc:
            raise DatabaseError(str(exc)) from exc

    def put_item(
        self,
        item: dict,
        overwrite: bool = True,
        condition: Optional[ConditionBase] = None,
    ) -> None:
        """Insert or replace an item in the DynamoDB table.

        Performs a DynamoDB PutItem operation

        By default, an existing item with the same primary key is overwritten. 
        When overwrite is False, the operation is performed only if the item
        does not already exist.

        Args:
            item: Dictionary containing the item attributes.
                Must include both the partition key (PK) and sort key (SK).

            overwrite: Whether an existing item can be replaced.
                True allows overwriting existing items.
                False prevents overwriting existing items.

            condition: Optional DynamoDB ConditionExpression that must
                evaluate to True for the operation to succeed.

        Returns:
            None

        Raises:
            ValueError: If the item does not contain both PK and SK.
            ConditionFailedError: If a conditional write operation fails.
            DatabaseError: If the DynamoDB put operation fails.
        """
        if self.PK not in item or self.SK not in item:
            raise ValueError("Item must contain PK or SK")

        if not overwrite:
            not_exists = Attr(self.PK).not_exists() & Attr(self.SK).not_exists()
            condition = not_exists if condition is None else (not_exists & condition)

        kwargs: dict[str, Any] = {"Item": self.to_dynamo(item)}
        if condition is not None:
            kwargs["ConditionExpression"] = condition

        self.run_write(self.table.put_item, kwargs)

    def update_item(
        self,
        pk: str,
        sk: str,
        updates: dict[str, Any],
        must_exist: bool = True,
        condition: Optional[ConditionBase] = None,
    ) -> dict:
        """Update an attribute of an existing DynamoDB item.

        Performs a DynamoDB UpdateItem operation

        The PK and SK attributes cannot be modified

        Args:
            pk: Partition key of the item to update.

            sk: Sort key of the item to update.

            updates: Dictionary containing attribute names and their
                corresponding new values.

            must_exist: Whether the item must already exist before
                the update is performed.

            condition: Optional DynamoDB ConditionExpression that must
                evaluate to True for the update to succeed.

        Returns:
            dict: The updated item containing all attributes after
                the update operation.

        Raises:
            ValueError: If updates is empty or contains PK or SK.
            ConditionFailedError: If the existence check or custom
                condition evaluates to False.
            DatabaseError: If the DynamoDB update operation fails.
        """
        if not updates:
            raise ValueError("updates should not be empty")

        if self.PK in updates or self.SK in updates:
            raise ValueError("Cannot update key attributes")

        names, values, parts = {}, {}, []

        for i, (field, val) in enumerate(updates.items()):
            # boto3 names condition placeholders #n0 and :v0, so avoid both here.
            names[f"#f{i}"] = field
            values[f":f{i}"] = self.to_dynamo(val)
            parts.append(f"#f{i} = :f{i}")

        kwargs: dict[str, Any] = {
            "Key": {self.PK: pk, self.SK: sk},
            "UpdateExpression": "SET " + ", ".join(parts),
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
            "ReturnValues": "ALL_NEW",
        }

        if must_exist:
            exists = Attr(self.PK).exists()
            condition = exists if condition is None else (exists & condition)

        if condition is not None:
            kwargs["ConditionExpression"] = condition

        resp = self.run_write(self.table.update_item, kwargs)
        return self.from_dynamo(resp.get("Attributes", {}))

    def delete_item(self, pk: str, sk: str, condition: Optional[ConditionBase] = None) -> None:
        """Delete a single item from the table using the PK and the SK

        Args:
            pk: Partition key of the item to delete
            sk: Sort key of the item to delete
            condition: Optional DynamoDB ConditionExpression that must 
                evaluate to True for the delete to succeed

        Returns:
            None

        Raises:
            ConditionFailedError: If the existence check or custom
                condition evaluates to False.
            DatabaseError: If the DynamoDB update operation fails.
        """
        kwargs: dict[str, Any] = {"Key": {self.PK: pk, self.SK: sk}}
        if condition is not None:
            kwargs["ConditionExpression"] = condition
        self.run_write(self.table.delete_item, kwargs)

    def acquire_lock(self, pk: str, sk: str, item: str) -> tuple[bool, bool]:
        """Try to reserve a unique value with a conditional put

        Args:
            pk: Partition key of the item to delete
            sk: Sort key of the item to delete
            item: The item for which lock is being acquired

        Returns:
            (acquired, created_by_this_call): ``acquired`` is True if this item
            owns the lock (newly created or already owned); ``created_by_this_call``
            is True only when this call wrote the lock item.
        """
        try:
            self.put_item(
                {
                    self.PK: pk,
                    self.SK: sk,
                    "item": item,
                    "created_at": datetime.now(timezone.utc),
                },
                overwrite=False,
            )
            return True, True
        except ConditionFailedError:
            existing = self.get_item(pk, sk)
            if existing is not None and existing.get("item") == item:
                return True, False
            return False, False

    def release_lock(self, pk: str, sk: str, item: str) -> None:
        """Best-effort removal of a lock created by a failed operation

            Args:
                pk: Partition key of the item to delete
                sk: Sort key of the item to delete
                item: The item for which lock is being removed 

            Returns:
                None
            """
        try:
            self.delete_item(
                pk,
                sk,
                condition=Attr("item").eq(item),
            )
        except ConditionFailedError:
            pass


    @staticmethod
    def to_dynamo(value: Any) -> Any:
        """Convert python values into DynamoDB-compatible values.

        Args:
            value: Python value to convert. Supports floats, dictionaries,
                lists, tuples, and sets.

        Returns:
            Any: DynamoDB-compatible representation of the supplied value.
        """
        if isinstance(value, float):
            return Decimal(str(value))

        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo = timezone.utc)
            else:
                value = value.astimezone(timezone.utc)
            return f"{Database.DATETIME_PREFIX}{value.isoformat()}"

        if isinstance(value, dict):
            return {k: Database.to_dynamo(v) for k, v in value.items()}

        if isinstance(value, (list, tuple)):
            return [Database.to_dynamo(v) for v in value]

        return value

    @staticmethod
    def from_dynamo(value: Any) -> Any:
        """Convert DynamoDB-returned values into native python values.

        Args:
            value: Value returned by DynamoDB or boto3.

        Returns:
            Any: Converted Python representation of the supplied value.
        """
        if isinstance(value, Decimal):
            return int(value) if value == value.to_integral_value() else float(value)

        if isinstance(value, str) and value.startswith(Database.DATETIME_PREFIX):
            iso_str = value[len(Database.DATETIME_PREFIX) :]
            try:
                return datetime.fromisoformat(iso_str)
            except ValueError:
                return value

        if isinstance(value, dict):
            return {k: Database.from_dynamo(v) for k, v in value.items()}

        if isinstance(value, list):
            return [Database.from_dynamo(v) for v in value]

        if isinstance(value, set):
            return {Database.from_dynamo(v) for v in value}

        return value

    @staticmethod
    def run_write(fn, kwargs: dict) -> dict:
        """Execute a DynamoDB write operation with error handling.

        Executes the supplied boto3 write method using the provided keyword arguments

        Args:
            fn: Boto3 DynamoDB write operation to execute.
                Examples include put_item and update_item.

            kwargs: Dictionary containing the keyword arguments required
                by the supplied DynamoDB operation.

        Returns:
            dict: Response returned by the executed DynamoDB operation.

        Raises:
            ConditionFailedError: If DynamoDB rejects the operation due
                to a failed conditional expression.

            DatabaseError: If any other DynamoDB ClientError occurs.
        """
        try:
            return fn(**kwargs)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code")
            if code == "ConditionalCheckFailedException":
                raise ConditionFailedError("Condition check failed") from e
            raise DatabaseError(str(e)) from e
        except BotoCoreError as e:
            raise DatabaseError(str(e)) from e
