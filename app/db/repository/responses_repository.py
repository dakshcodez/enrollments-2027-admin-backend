"""Repository layer for response persistence in DynamoDB."""

from __future__ import annotations
from datetime import datetime, timezone

from boto3.dynamodb.conditions import Attr

from ..db import Database
from ..models import Response, RoundAttempt, RoundStatus
from .applications_repository import ApplicationsRepository


class ResponsesRepository:
    """Reads and writes responses.

    PK: CYCLE#<cycle>#ROUND#<nn>#APPL#<application_id>
    SK: RESPONSE#<question_id>
    """

    def __init__(self, db: Database, applications: ApplicationsRepository) -> None:
        self.db = db
        self.applications = applications

    @staticmethod
    def _pk(cycle: int, round_number: int, application_id: str) -> str:
        return f"CYCLE#{cycle}#ROUND#{round_number:02d}#APPL#{application_id}"

    @staticmethod
    def _sk(question_id: str) -> str:
        return f"RESPONSE#{question_id}"

    def _from_item(
        self, item: dict, cycle: int, round_number: int, application_id: str
    ) -> Response:
        return Response(
            id=item[self.db.SK].removeprefix("RESPONSE#"),
            cycle=cycle,
            round_number=round_number,
            application_id=application_id,
            response=item["response"],
            created_at=item["created_at"],
            last_modified_at=item["last_modified_at"],
        )

    def get_response(
        self, cycle: int, round_number: int, application_id: str, question_id: str
    ) -> Response | None:
        """Retrieve one response, or None if not found."""
        item = self.db.get_item(
            self._pk(cycle, round_number, application_id), self._sk(question_id)
        )
        if item is None:
            return None
        return self._from_item(item, cycle, round_number, application_id)

    def get_responses_from_application(
        self, cycle: int, round_number: int, application_id: str, *, consistent_read: bool = False
    ) -> list[Response]:
        """Retrieve all responses of an application for a round (AAP6)."""
        items = self.db.query(
            self._pk(cycle, round_number, application_id),
            sk_begins_with="RESPONSE#",
            consistent_read=consistent_read,
        )
        return [
            self._from_item(item, cycle, round_number, application_id) for item in items
        ]

    def get_round_responses(self, cycle: int, round_number: int) -> list[Response]:
        """Read legacy and current answers without a separate query per applicant."""
        prefix = self._pk(cycle, round_number, "")
        rows = self.db.scan(
            filter_condition=Attr(self.db.PK).begins_with(prefix)
            & Attr(self.db.SK).begins_with("RESPONSE#")
        )
        return [
            self._from_item(row, cycle, round_number, row[self.db.PK].removeprefix(prefix))
            for row in rows
        ]

    def reset_quiz(
        self, attempt: RoundAttempt, question_ids: set[str], published_rounds: str
    ) -> None:
        """Remove only the observed attempt and its answers, rechecking eligibility."""
        cycle, app_id = attempt.cycle, attempt.application_id
        pk = self._pk(cycle, 1, app_id)
        self.db.transact_write([
            {"ConditionCheck": {
                "Key": {"PK": f"CYCLE#{cycle}", "SK": "ROUND#01"},
                "ConditionExpression": "#status = :active",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {":active": RoundStatus.ACTIVE.value},
            }},
            {"ConditionCheck": {
                "Key": {"PK": f"CYCLE#{cycle}#ROUND#01", "SK": f"RESULT#{app_id}"},
                "ConditionExpression": "attribute_not_exists(PK)",
            }},
            {"ConditionCheck": {
                "Key": {"PK": "APP_FLAGS", "SK": "SELF"},
                "ConditionExpression": (
                    "attribute_not_exists(PK) OR current_cycle = :cycle AND published_rounds = :published"
                ),
                "ExpressionAttributeValues": {":cycle": cycle, ":published": published_rounds},
            }},
            {"Delete": {
                "Key": {"PK": pk, "SK": "ATTEMPT"},
                "ConditionExpression": "started_at = :started",
                "ExpressionAttributeValues": {":started": attempt.started_at},
            }},
            *[
                {"Delete": {"Key": {"PK": pk, "SK": self._sk(question_id)}}}
                for question_id in sorted(question_ids)
            ],
        ])

    def _round_numbers(self, cycle: int) -> list[int]:
        """Round numbers of a cycle (PK: CYCLE#<cycle>, SK: ROUND#<nn>)."""
        items = self.db.query(f"CYCLE#{cycle}", sk_begins_with="ROUND#")
        return [int(item[self.db.SK].removeprefix("ROUND#")) for item in items]

    def get_responses_from_user(
        self,
        user_id: str,
        cycle: int | None = None,
        round_number: int | None = None,
    ) -> list[Response]:
        """Retrieve a user's responses across all of their applications.

        Args:
            user_id: Identifier of the user.
            cycle: Optional enrollment cycle. All cycles if omitted.
            round_number: Optional round. All rounds if omitted.

        Returns:
            list[Response]: Matching responses (empty list if none).
        """
        responses: list[Response] = []
        rounds_by_cycle: dict[int, list[int]] = {}

        for application in self.applications.get_applications_from_user(user_id, cycle):
            if round_number is not None:
                rounds = [round_number]
            else:
                if application.cycle not in rounds_by_cycle:
                    rounds_by_cycle[application.cycle] = self._round_numbers(
                        application.cycle
                    )
                rounds = rounds_by_cycle[application.cycle]

            for number in rounds:
                responses.extend(
                    self.get_responses_from_application(
                        application.cycle, number, application.id
                    )
                )
        return responses

    def _to_item(self, response: Response) -> dict:
        return {
            self.db.PK: self._pk(
                response.cycle, response.round_number, response.application_id
            ),
            self.db.SK: self._sk(response.id),
            "response": response.response,
            "created_at": response.created_at,
            "last_modified_at": response.last_modified_at,
        }

    def create_response(
        self, response: Response, *, attempt_started_at: datetime | None = None
    ) -> Response:
        """Persist a new response without overwriting an existing answer."""
        now = datetime.now(timezone.utc)
        stored = response.model_copy(update={"created_at": now, "last_modified_at": now})
        item = self._to_item(stored)
        if attempt_started_at is None:
            self.db.put_item(item, overwrite=False)
        else:
            # A response validated just before a reset must not recreate a stale answer.
            self.db.transact_write([
                {"ConditionCheck": {
                    "Key": {"PK": item[self.db.PK], "SK": "ATTEMPT"},
                    "ConditionExpression": "started_at = :started",
                    "ExpressionAttributeValues": {":started": attempt_started_at},
                }},
                {"Put": {"Item": item, "ConditionExpression": "attribute_not_exists(PK)"}},
            ])
        return stored

    def update_response(
        self,
        cycle: int,
        round_number: int,
        application_id: str,
        question_id: str,
        response: str,
    ) -> Response:
        """Update an existing response while preserving its original creation timestamp."""
        updated = self.db.update_item(
            self._pk(cycle, round_number, application_id),
            self._sk(question_id),
            {
                "response": response,
                "last_modified_at": datetime.now(timezone.utc),
            },
            must_exist=True,
        )
        return self._from_item(updated, cycle, round_number, application_id)

    def save_response(self, response: Response) -> Response:
        """Creates the response, or replaces the earlier answer to that question."""
        self.db.put_item(self._to_item(response))

        return response
