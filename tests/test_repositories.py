"""Repository behavior against an in-memory Database substitute."""

import unittest
from datetime import datetime, timezone

from boto3.dynamodb.conditions import AttributeBase, ConditionBase

from app.db import ConditionFailedError, Database
from app.db.models import (
    Admin,
    Application,
    ApplicationStatus,
    Domain,
    Response,
    ResultStatus,
    Round,
    RoundAttempt,
    RoundResult,
    RoundStatus,
    Subdomain,
    User,
)
from app.db.repository import (
    AdminsRepository,
    ApplicationsRepository,
    AttemptsRepository,
    DomainsRepository,
    ResponsesRepository,
    ResultsRepository,
    RoundsRepository,
    UsersRepository,
)


NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)
LATER = datetime(2027, 1, 2, tzinfo=timezone.utc)


def _matches_condition(item: dict, condition: ConditionBase) -> bool:
    """Evaluate a boto3 Attr/AND condition expression against an in-memory item."""
    expr = condition.get_expression()
    op = expr["operator"]
    values = expr["values"]
    if op == "=":
        lhs, rhs = values
        if isinstance(lhs, AttributeBase):
            return item.get(lhs.name) == rhs
    if op == "begins_with":
        lhs, rhs = values
        if isinstance(lhs, AttributeBase):
            value = item.get(lhs.name)
            return isinstance(value, str) and value.startswith(rhs)
    if op == "AND":
        return all(_matches_condition(item, child) for child in values)
    raise NotImplementedError(f"Unsupported condition operator in MemoryDatabase: {op!r}")


class MemoryDatabase:
    PK = "PK"
    SK = "SK"
    to_dynamo = staticmethod(Database.to_dynamo)
    from_dynamo = staticmethod(Database.from_dynamo)

    def __init__(self):
        self.items = {}

    def batch_get(self, keys):
        return [self.get_item(*key) for key in dict.fromkeys(keys) if key in self.items]

    def transact_write(self, actions):
        """Evaluate the subset of DynamoDB expressions used by our transactions."""
        pending = self.items.copy()
        for action in self.to_dynamo(actions):
            [(operation, params)] = action.items()
            fields = params.get("Key") or params["Item"]
            key = (fields["PK"], fields["SK"])
            current = self.items.get(key, {})
            names = params.get("ExpressionAttributeNames", {})
            values = params.get("ExpressionAttributeValues", {})

            def holds(term):
                if term.startswith("attribute_not_exists("):
                    return term.removeprefix("attribute_not_exists(")[:-1] not in current
                if term.startswith("attribute_exists("):
                    return term.removeprefix("attribute_exists(")[:-1] in current
                field, token = term.split(" = ")
                return current.get(names.get(field, field)) == values[token]

            condition = params.get("ConditionExpression")
            if condition and not any(
                all(holds(term) for term in part.split(" AND "))
                for part in condition.split(" OR ")
            ):
                raise ConditionFailedError("Transaction conflict")
            if operation == "Put":
                pending[key] = fields
            elif operation == "Delete":
                pending.pop(key, None)
            elif operation == "Update":
                updated = current.copy()
                for change in params["UpdateExpression"].removeprefix("SET ").split(", "):
                    field, token = change.split(" = ")
                    updated[names.get(field, field)] = values[token]
                pending[key] = updated
            elif operation != "ConditionCheck":
                raise NotImplementedError(operation)
        self.items = pending

    def put_item(self, item, overwrite=True, condition=None):
        key = (item[self.PK], item[self.SK])
        if (not overwrite and key in self.items) or (
            condition is not None and key not in self.items
        ):
            raise ConditionFailedError("Condition check failed")
        self.items[key] = self.to_dynamo(item)

    def get_item(self, pk, sk):
        item = self.items.get((pk, sk))
        return self.from_dynamo(item) if item is not None else None

    def update_item(self, pk, sk, updates, must_exist=True, condition=None):
        key = (pk, sk)
        if must_exist and key not in self.items:
            raise ConditionFailedError("Condition check failed")
        current = dict(self.items.get(key, {self.PK: pk, self.SK: sk}))
        for field, value in updates.items():
            current[field] = self.to_dynamo(value)
        self.items[key] = current
        return self.from_dynamo(current)

    def scan(self, filter_condition=None, limit=None):
        if limit is not None and limit < 0:
            raise ValueError("limit should be a positive number")
        decoded = self.from_dynamo(list(self.items.values()))
        if filter_condition is not None:
            decoded = [
                item for item in decoded if _matches_condition(item, filter_condition)
            ]
        if limit is not None:
            decoded = decoded[:limit]
        return decoded

    def query(
        self,
        pk,
        sk_eq=None,
        sk_begins_with=None,
        sk_between=None,
        filter_condition=None,
        limit=None,
        scan_forward=True,
        consistent_read=False,
        index_name=None,
        pk_name=None,
        sk_name=None,
    ):
        if sum(x is not None for x in (sk_eq, sk_begins_with, sk_between)) > 1:
            raise ValueError("Use only one of sk_eq / sk_begins_with / sk_between")
        if index_name is not None and consistent_read:
            raise ValueError("Strongly consistent reads are not supported on GSIs")

        pk_attr = pk_name or (f"{index_name}PK" if index_name else self.PK)
        sk_attr = sk_name or (f"{index_name}SK" if index_name else self.SK)

        matched = []
        for item in self.items.values():
            if item.get(pk_attr) != pk:
                continue
            sk_val = item.get(sk_attr)
            if sk_eq is not None and sk_val != sk_eq:
                continue
            if sk_begins_with is not None and not (
                isinstance(sk_val, str) and sk_val.startswith(sk_begins_with)
            ):
                continue
            if sk_between is not None and not (
                isinstance(sk_val, str) and sk_between[0] <= sk_val <= sk_between[1]
            ):
                continue
            matched.append(item)

        matched.sort(key=lambda item: item.get(sk_attr, ""), reverse=not scan_forward)
        decoded = self.from_dynamo(matched)
        if filter_condition is not None:
            decoded = [
                item for item in decoded if _matches_condition(item, filter_condition)
            ]
        if limit is not None:
            decoded = decoded[:limit]
        return decoded


class RoundsRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.repo = RoundsRepository(self.db)

    def test_round_lookup_and_active_round(self):
        draft = Round(cycle=2027, number=1, created_at=NOW, last_modified_at=NOW)
        active = Round(
            cycle=2027,
            number=2,
            status=RoundStatus.ACTIVE,
            created_at=NOW,
            last_modified_at=NOW,
        )
        self.repo.create_round(draft)
        self.repo.create_round(active)

        self.assertEqual(self.repo.get_round(2027, 1), draft)
        self.assertEqual(self.repo.get_rounds(2027), [draft, active])
        self.assertEqual(self.repo.get_active_round(2027), active)
        self.assertIsNone(self.repo.get_active_round(2028))
        with self.assertRaises(ConditionFailedError):
            self.repo.create_round(draft)

        second_active = draft.model_copy(update={"status": RoundStatus.ACTIVE})
        self.repo.update_round(second_active)
        with self.assertRaises(ValueError):
            self.repo.get_active_round(2027)

    def test_update_requires_existing_round(self):
        round_ = Round(cycle=2027, number=1, created_at=NOW, last_modified_at=NOW)
        with self.assertRaises(ConditionFailedError):
            self.repo.update_round(round_)


class ResultsRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.repo = ResultsRepository(self.db)

    def test_results_by_round_and_application(self):
        rounds = RoundsRepository(self.db)
        for number in (1, 2):
            rounds.create_round(
                Round(cycle=2027, number=number, created_at=NOW, last_modified_at=NOW)
            )
        first = RoundResult(
            cycle=2027,
            round_number=1,
            application_id="a1",
            score=2.5,
            status=ResultStatus.QUALIFIED,
            created_at=NOW,
            last_modified_at=NOW,
        )
        second = RoundResult(
            cycle=2027,
            round_number=2,
            application_id="a1",
            score=3,
            status=ResultStatus.DISQUALIFIED,
            created_at=NOW,
            last_modified_at=NOW,
        )
        other = first.model_copy(update={"application_id": "a2"})
        self.repo.create_result(first, user_id="u1")
        self.repo.create_result(second, user_id="u1")
        self.repo.create_result(other, user_id="u2")

        self.assertEqual(self.repo.get_result(2027, 1, "a1"), first)
        # GSI4 sorts descending by SCORE#<score>#USER#<user_id>#APPL#<app_id>
        self.assertEqual(self.repo.get_results_for_round(2027, 1), [other, first])
        self.assertEqual(self.repo.get_results_for_application(2027, "a1"), [first, second])
        self.assertEqual(self.repo.get_results_for_application(2027, "missing"), [])
        with self.assertRaises(ConditionFailedError):
            self.repo.create_result(first, user_id="u1")

        # Verify GSI3 / GSI4 key formatting on stored items
        raw = self.db.items[("CYCLE#2027#ROUND#01", "RESULT#a1")]
        self.assertEqual(raw["GSI3PK"], "USER#u1")
        self.assertEqual(raw["GSI3SK"], "CYCLE#2027#ROUND#01#APPL#a1")
        self.assertEqual(raw["GSI4PK"], "CYCLE#2027#ROUND#01")
        self.assertEqual(raw["GSI4SK"], "SCORE#0002.5#USER#u1#APPL#a1")

    def test_update_requires_existing_result_and_updates_gsi_keys(self):
        result = RoundResult(
            cycle=2027,
            round_number=1,
            application_id="a1",
            score=0,
            status=ResultStatus.DISQUALIFIED,
            created_at=NOW,
            last_modified_at=NOW,
        )
        with self.assertRaises(ConditionFailedError):
            self.repo.update_result(result, user_id="u1")

        self.repo.create_result(result, user_id="u1")
        improved = result.model_copy(
            update={"score": 12.5, "status": ResultStatus.QUALIFIED, "last_modified_at": LATER}
        )
        self.repo.update_result(improved, user_id="u1")
        self.assertEqual(self.repo.get_result(2027, 1, "a1"), improved)
        self.assertEqual(
            self.db.items[("CYCLE#2027#ROUND#01", "RESULT#a1")]["GSI4SK"],
            "SCORE#0012.5#USER#u1#APPL#a1",
        )

    def test_user_results_and_leaderboard(self):
        expected = []
        for cycle, round_no, app_id, user_id, score in (
            (2026, 1, "a1", "u1", 2),
            (2027, 1, "a2", "u1", 4),
            (2027, 1, "a3", "u1", 8),
            (2027, 1, "a4", "u2", 8),
        ):
            result = RoundResult(
                cycle=cycle,
                round_number=round_no,
                application_id=app_id,
                score=score,
                status=ResultStatus.QUALIFIED,
                created_at=NOW,
                last_modified_at=NOW,
            )
            self.repo.create_result(result, user_id=user_id)
            if user_id == "u1":
                expected.append(result)

        self.assertEqual(self.repo.get_results_from_user("u1"), expected)
        self.assertEqual(self.repo.get_results_from_user("u1", 2027), expected[1:])
        self.assertEqual(self.repo.get_results_from_user("missing"), [])
        self.assertEqual(self.repo.get_results_from_user("u1", 2028), [])
        # Ties break descending by USER#<user_id>#APPL#<app_id> (u2 > u1)
        self.assertEqual(
            [r.application_id for r in self.repo.get_results_for_round(2027, 1)],
            ["a4", "a3", "a2"],
        )
        with self.assertRaises(ValueError):
            self.repo.get_results_from_user("")
        with self.assertRaises(ValueError):
            self.repo.create_result(expected[0], user_id="")


class DomainsRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.repo = DomainsRepository(self.db)

    def test_domains_and_subdomains(self):
        tech = Domain(code="TECH", name="Technology", created_at=NOW, last_modified_at=NOW)
        design = Domain(code="DESIGN", name="Design", created_at=NOW, last_modified_at=NOW)
        web = Subdomain(
            domain_code="TECH", code="WEB", name="Web", created_at=NOW, last_modified_at=NOW
        )
        ui = Subdomain(
            domain_code="DESIGN", code="UI", name="UI", created_at=NOW, last_modified_at=NOW
        )
        for domain in (tech, design):
            self.repo.create_domain(domain)
        for subdomain in (web, ui):
            self.repo.create_subdomain(subdomain)

        self.assertEqual(self.repo.get_domain("TECH"), tech)
        self.assertEqual(self.repo.get_domains(), [design, tech])
        self.assertEqual(self.repo.get_subdomain("TECH", "WEB"), web)
        self.assertEqual(self.repo.get_subdomains("TECH"), [web])
        self.assertEqual(self.repo.get_subdomains(), [ui, web])
        with self.assertRaises(ConditionFailedError):
            self.repo.create_subdomain(web)

        renamed = web.model_copy(update={"name": "Web Development"})
        self.repo.update_subdomain(renamed)
        self.assertEqual(self.repo.get_subdomain("TECH", "WEB"), renamed)

    def test_update_requires_existing_domain(self):
        domain = Domain(code="TECH", name="Technology", created_at=NOW, last_modified_at=NOW)
        with self.assertRaises(ConditionFailedError):
            self.repo.update_domain(domain)


class ApplicationsRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.repo = ApplicationsRepository(self.db)

    def test_gsi_queries_and_updates(self):
        a1 = Application(
            id="001",
            user_id="u1",
            cycle=2026,
            domain_code="TECH",
            subdomain_code="CC",
            status=ApplicationStatus.IN_PROGRESS,
            created_at=NOW,
            last_modified_at=NOW,
        )
        a2 = Application(
            id="002",
            user_id="u1",
            cycle=2026,
            domain_code="TECH_AI",
            subdomain_code="CC2",
            status=ApplicationStatus.ACCEPTED,
            created_at=NOW,
            last_modified_at=NOW,
        )
        a3 = Application(
            id="003",
            user_id="u2",
            cycle=2026,
            domain_code="DESIGN",
            subdomain_code="UIUX",
            status=ApplicationStatus.ACCEPTED,
            created_at=NOW,
            last_modified_at=NOW,
        )
        for app in (a1, a2, a3):
            self.repo.create_application(app)

        raw = self.db.items[("USER#u1", "CYCLE#2026#APPL#001")]
        self.assertEqual(raw["GSI1PK"], "CYCLE#2026")
        self.assertEqual(
            raw["GSI1SK"],
            "DOMAIN#TECH#SUBDOMAIN#CC#STATUS#IN_PROGRESS#USER#u1#APPL#001",
        )
        self.assertEqual(raw["GSI2PK"], "CYCLE#2026#STATUS#IN_PROGRESS")
        self.assertEqual(raw["GSI2SK"], "DOMAIN#TECH#SUBDOMAIN#CC#USER#u1#APPL#001")

        # Duplicate (user, cycle, subdomain) blocked
        with self.assertRaises(ValueError):
            self.repo.create_application(a1.model_copy(update={"id": "099"}))

        # GSI1 discovery (AAP2, AAP3) with prefix boundaries and subdomain-only filter
        self.assertEqual(len(self.repo.get_applications_by_cycle(2026)), 3)
        self.assertEqual(self.repo.get_applications_by_domain(2026, "TECH"), [a1])
        self.assertEqual(self.repo.get_applications_by_domain(2026, "TECH", "CC"), [a1])
        self.assertEqual(self.repo.get_applications_by_domain(2026, subdomain_code="UIUX"), [a3])

        # GSI2 status query (AAP4)
        self.assertEqual(
            self.repo.get_applications_by_status(2026, ApplicationStatus.ACCEPTED),
            [a3, a2],
        )

        # Updating status keeps GSI1SK, GSI2PK, and GSI2SK in sync
        a1_accepted = self.repo.update_application_status(
            "u1", 2026, "001", ApplicationStatus.ACCEPTED
        )
        self.assertEqual(a1_accepted.status, ApplicationStatus.ACCEPTED)
        self.assertEqual(a1_accepted.created_at, NOW)
        self.assertNotEqual(a1_accepted.last_modified_at, NOW)
        self.assertEqual(
            self.repo.get_applications_by_status(2026, ApplicationStatus.IN_PROGRESS),
            [],
        )
        self.assertEqual(len(self.repo.get_applications_by_status(2026, ApplicationStatus.ACCEPTED)), 3)

        # Updating selection keeps GSI1 & GSI2 keys in sync and prevents duplicate subdomain
        with self.assertRaises(ValueError):
            self.repo.update_application_selection("u1", 2026, "001", subdomain_code="CC2")

        a1_moved = self.repo.update_application_selection(
            "u1", 2026, "001", domain_code="MGMT", subdomain_code="OPS"
        )
        self.assertEqual(a1_moved.domain_code, "MGMT")
        self.assertEqual(a1_moved.subdomain_code, "OPS")
        self.assertEqual(a1_moved.status, ApplicationStatus.ACCEPTED)
        self.assertEqual(self.repo.get_applications_by_domain(2026, "TECH"), [])
        self.assertEqual(self.repo.get_applications_by_domain(2026, "MGMT", "OPS"), [a1_moved])

        # Consistent read on GSI is rejected
        with self.assertRaises(ValueError):
            self.db.query("CYCLE#2026", consistent_read=True, index_name="GSI1")


class UsersAndResponsesRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.users = UsersRepository(self.db)
        self.apps = ApplicationsRepository(self.db)
        self.responses = ResponsesRepository(self.db, self.apps)

    def test_user_and_response_roundtrip(self):
        user = User(
            id="u1",
            username="apte",
            name="Apte",
            reg_no="25BCE2349",
            email="apte@example.com",
            mobile_no="9999999999",
            firebase_uid="fb_u1",
            created_at=NOW,
            last_modified_at=NOW,
        )
        self.users.create_user(user)
        self.assertEqual(self.users.get_user("u1"), user)
        self.assertEqual(self.users.get_user_by_firebase_uid("fb_u1"), user)
        self.assertIsNone(self.users.get_user_by_firebase_uid("missing"))
        with self.assertRaises(ValueError):
            self.users.get_user_by_firebase_uid("   ")

        raw_u1 = self.db.items[("USER#u1", "PROFILE")]
        self.assertEqual(raw_u1["GSI5PK"], "FIREBASE#fb_u1")
        self.assertEqual(raw_u1["GSI5SK"], "PROFILE")

        # Sparse GSI5: preloaded user without firebase_uid omits GSI5 keys
        preloaded = User(
            id="u2",
            name="Preloaded",
            reg_no="25BCE2350",
            email="preloaded@example.com",
            created_at=NOW,
            last_modified_at=NOW,
        )
        self.users.create_user(preloaded)
        self.assertEqual(self.users.get_user("u2"), preloaded)
        raw_u2 = self.db.items[("USER#u2", "PROFILE")]
        self.assertNotIn("GSI5PK", raw_u2)
        self.assertNotIn("GSI5SK", raw_u2)

        response = Response(
            id="q1",
            cycle=2027,
            round_number=1,
            application_id="a1",
            response="a",
            created_at=NOW,
            last_modified_at=NOW,
        )
        self.responses.save_response(response)
        self.assertEqual(self.responses.get_response(2027, 1, "a1", "q1"), response)

        created = self.responses.create_response(
            response.model_copy(update={"id": "q2", "response": "initial"})
        )
        with self.assertRaises(ConditionFailedError):
            self.responses.create_response(created)
        updated = self.responses.update_response(2027, 1, "a1", "q2", "edited")
        self.assertEqual(updated.created_at, created.created_at)
        self.assertEqual(updated.response, "edited")

        attempts = AttemptsRepository(self.db)
        attempt = RoundAttempt(
            cycle=2027,
            round_number=1,
            application_id="a1",
            question_ids=["q1", "q2"],
            started_at=NOW,
            expires_at=LATER,
            created_at=NOW,
            last_modified_at=NOW,
        )
        attempts.create_attempt(attempt)
        self.assertEqual(attempts.get_attempt(2027, 1, "a1"), attempt)
        with self.assertRaises(ConditionFailedError):
            attempts.create_attempt(attempt)


class AdminsRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.db = MemoryDatabase()
        self.repo = AdminsRepository(self.db)

    def test_admin_roundtrip_and_firebase_lookup(self):
        admin = Admin(
            id="a1",
            name="Admin One",
            email="admin@example.com",
            firebase_uid="fb_admin_1",
            created_at=NOW,
            last_modified_at=NOW,
        )
        self.repo.create_admin(admin)
        self.assertEqual(self.repo.get_admin("a1"), admin)
        self.assertEqual(self.repo.get_admin_by_firebase_uid("fb_admin_1"), admin)
        self.assertIsNone(self.repo.get_admin_by_firebase_uid("missing"))
        with self.assertRaises(ValueError):
            self.repo.get_admin_by_firebase_uid("   ")

        raw_a1 = self.db.items[("ADMIN#a1", "PROFILE")]
        self.assertEqual(raw_a1["GSI6PK"], "FIREBASE#fb_admin_1")
        self.assertEqual(raw_a1["GSI6SK"], "PROFILE")

        # Sparse GSI6: preloaded admin without firebase_uid omits GSI6 keys
        preloaded = Admin(
            id="a2",
            name="Preloaded Admin",
            email="preloaded@example.com",
            created_at=NOW,
            last_modified_at=NOW,
        )
        self.repo.create_admin(preloaded)
        self.assertEqual(self.repo.get_admin("a2"), preloaded)
        raw_a2 = self.db.items[("ADMIN#a2", "PROFILE")]
        self.assertNotIn("GSI6PK", raw_a2)
        self.assertNotIn("GSI6SK", raw_a2)

    def test_create_admin_duplicate_raises(self):
        admin = Admin(
            id="a1",
            name="Admin One",
            email="admin@example.com",
            created_at=NOW,
            last_modified_at=NOW,
        )
        self.repo.create_admin(admin)
        with self.assertRaises(ConditionFailedError):
            self.repo.create_admin(admin)

    def test_update_admin(self):
        admin = Admin(
            id="a1",
            name="Admin One",
            email="admin@example.com",
            firebase_uid="fb_admin_1",
            created_at=NOW,
            last_modified_at=NOW,
        )
        self.repo.create_admin(admin)
        updated = self.repo.update_admin("a1", {"name": "Admin One Updated"})
        self.assertEqual(updated.name, "Admin One Updated")
        self.assertEqual(updated.email, "admin@example.com")
        self.assertNotEqual(updated.last_modified_at, NOW)

    def test_get_admin_missing_returns_none(self):
        self.assertIsNone(self.repo.get_admin("missing"))


if __name__ == "__main__":
    unittest.main()
