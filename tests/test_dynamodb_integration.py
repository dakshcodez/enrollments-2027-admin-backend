"""Exercise the repositories against an actual DynamoDB Local endpoint.

Run with DYNAMODB_TEST_ENDPOINT_URL=http://127.0.0.1:18000.
Each test creates and deletes its own table.
"""

import os
import re
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.auth.dependencies import FirebaseClaims, get_current_user, get_token_claims
from app.config import Settings, get_settings
from app.db import ConditionFailedError, Database
from app.db.models import (
    Admin,
    Application,
    ApplicationStatus,
    Domain,
    ResultStatus,
    Round,
    RoundResult,
    RoundStatus,
    Subdomain,
    User,
)
from app.db.repository import (
    AdminsRepository,
    ApplicationsRepository,
    DomainsRepository,
    ResultsRepository,
    RoundsRepository,
    UsersRepository,
)
from app.dependencies import get_database
from app.main import create_app


@contextmanager
def local_database():
    """Give each test an isolated table with the production key layout."""
    endpoint = os.getenv("DYNAMODB_TEST_ENDPOINT_URL")
    if not endpoint:
        raise unittest.SkipTest("Set DYNAMODB_TEST_ENDPOINT_URL to run DynamoDB Local tests")
    if not re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):[0-9]+/?", endpoint):
        raise ValueError("DYNAMODB_TEST_ENDPOINT_URL must point to localhost")

    table_name = f"enrollments-repositories-test-{uuid4().hex}"
    env = {
        "AWS_ACCESS_KEY_ID": "localtest",
        "AWS_SECRET_ACCESS_KEY": "localtest",
        "AWS_REGION": "us-east-1",
        "DYNAMODB_ENDPOINT_URL": endpoint,
        "DYNAMODB_TABLE_NAME": table_name,
    }

    def schema(prefix):
        return [
            {"AttributeName": f"{prefix}PK", "KeyType": "HASH"},
            {"AttributeName": f"{prefix}SK", "KeyType": "RANGE"},
        ]

    indexes = [f"GSI{i}" for i in range(1, 7)]
    with patch.dict(os.environ, env):
        db = Database()
        table = db.resource.create_table(
            TableName=table_name,
            KeySchema=schema(""),
            AttributeDefinitions=[
                {"AttributeName": key["AttributeName"], "AttributeType": "S"}
                for prefix in ["", *indexes]
                for key in schema(prefix)
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": index,
                    "KeySchema": schema(index),
                    "Projection": {"ProjectionType": "ALL"},
                }
                for index in indexes
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        try:
            table.wait_until_exists()
            yield db
        finally:
            table.delete()


class DynamoDBIntegrationTests(unittest.TestCase):
    def test_repositories_against_dynamodb_local(self):
        with local_database() as db:
            rounds = RoundsRepository(db)
            results = ResultsRepository(db)
            domains = DomainsRepository(db)
            applications = ApplicationsRepository(db)
            users = UsersRepository(db)
            now = datetime(2027, 1, 1, tzinfo=timezone.utc)

            with self.assertRaises(ValueError):
                db.query("CYCLE#2027", consistent_read=True, index_name="GSI1")

            user = User(
                id="user-1",
                username="apte",
                name="Apte",
                reg_no="25BCE2349",
                email="apte@example.com",
                mobile_no="9999999999",
                firebase_uid="fb-user-1",
                created_at=now,
                last_modified_at=now,
            )
            preloaded_user = User(
                id="user-2",
                name="Preloaded",
                reg_no="25BCE2350",
                email="preloaded@example.com",
                created_at=now,
                last_modified_at=now,
            )
            users.create_user(user)
            users.create_user(preloaded_user)
            self.assertEqual(users.get_user("user-1"), user)
            self.assertEqual(users.get_user_by_firebase_uid("fb-user-1"), user)
            self.assertIsNone(users.get_user_by_firebase_uid("missing"))
            self.assertEqual(users.get_user("user-2"), preloaded_user)

            round_ = Round(
                cycle=2027,
                number=1,
                status=RoundStatus.ACTIVE,
                created_at=now,
                last_modified_at=now,
            )
            rounds.create_round(round_)
            self.assertEqual(rounds.get_round(2027, 1), round_)
            self.assertEqual(rounds.get_rounds(2027), [round_])
            self.assertEqual(rounds.get_active_round(2027), round_)
            with self.assertRaises(ConditionFailedError):
                rounds.create_round(round_)
            closed = round_.model_copy(update={"status": RoundStatus.CLOSED})
            rounds.update_round(closed)
            self.assertIsNone(rounds.get_active_round(2027))

            app1 = Application(
                id="app-1",
                user_id="user-1",
                cycle=2027,
                domain_code="TECH",
                subdomain_code="CC",
                status=ApplicationStatus.IN_PROGRESS,
                created_at=now,
                last_modified_at=now,
            )
            app2 = Application(
                id="app-2",
                user_id="user-2",
                cycle=2027,
                domain_code="DESIGN",
                subdomain_code="UI",
                status=ApplicationStatus.ACCEPTED,
                created_at=now,
                last_modified_at=now,
            )
            applications.create_application(app1)
            applications.create_application(app2)
            self.assertEqual(len(applications.get_applications_by_cycle(2027)), 2)
            self.assertEqual(applications.get_applications_by_domain(2027, "TECH", "CC"), [app1])
            self.assertEqual(applications.get_applications_by_domain(2027, subdomain_code="UI"), [app2])
            self.assertEqual(
                applications.get_applications_by_status(2027, ApplicationStatus.ACCEPTED),
                [app2],
            )
            app1_accepted = applications.update_application_status(
                "user-1", 2027, "app-1", ApplicationStatus.ACCEPTED
            )
            self.assertEqual(
                len(applications.get_applications_by_status(2027, ApplicationStatus.ACCEPTED)),
                2,
            )
            app1_moved = applications.update_application_selection(
                "user-1", 2027, "app-1", domain_code="MGMT", subdomain_code="OPS"
            )
            self.assertEqual(app1_moved.status, app1_accepted.status)
            self.assertEqual(applications.get_applications_by_domain(2027, "TECH"), [])
            self.assertEqual(
                applications.get_applications_by_domain(2027, "MGMT", "OPS"),
                [app1_moved],
            )

            result = RoundResult(
                cycle=2027,
                round_number=1,
                application_id="app-1",
                score=3.5,
                status=ResultStatus.QUALIFIED,
                created_at=now,
                last_modified_at=now,
            )
            results.create_result(result, user_id="user-1")
            self.assertEqual(results.get_result(2027, 1, "app-1"), result)
            self.assertEqual(results.get_results_for_round(2027, 1), [result])
            self.assertEqual(results.get_results_for_application(2027, "app-1"), [result])
            revised = result.model_copy(update={"score": 4.0})
            results.update_result(revised, user_id="user-1")
            self.assertEqual(results.get_result(2027, 1, "app-1"), revised)

            higher = result.model_copy(update={"application_id": "app-2", "score": 9.5})
            results.create_result(higher, user_id="user-2")
            self.assertEqual(results.get_results_for_round(2027, 1), [higher, revised])
            self.assertEqual(results.get_results_from_user("user-1"), [revised])
            self.assertEqual(results.get_results_from_user("user-1", 2027), [revised])
            self.assertEqual(results.get_results_from_user("user-1", 2028), [])
            self.assertEqual(results.get_results_from_user("missing"), [])

            domain = Domain(
                code="TECH", name="Technology", created_at=now, last_modified_at=now
            )
            subdomain = Subdomain(
                domain_code="TECH", code="WEB", name="Web", created_at=now, last_modified_at=now
            )
            domains.create_domain(domain)
            domains.create_subdomain(subdomain)
            self.assertEqual(domains.get_domain("TECH"), domain)
            self.assertEqual(domains.get_domains(), [domain])
            self.assertEqual(domains.get_subdomain("TECH", "WEB"), subdomain)
            self.assertEqual(domains.get_subdomains("TECH"), [subdomain])
            self.assertEqual(domains.get_subdomains(), [subdomain])
            renamed = subdomain.model_copy(update={"name": "Web Development"})
            domains.update_subdomain(renamed)
            self.assertEqual(domains.get_subdomain("TECH", "WEB"), renamed)
            self._check_application_withdrawal(db, user)

    def _check_application_withdrawal(self, db: Database, user: User) -> None:
        """Exercise HTTP withdrawal and its conditional writes against DynamoDB."""
        app = create_app()
        settings = Settings(current_cycle=2027, enrollment_open=True, domain_selection_enabled=True)
        app.dependency_overrides[get_database] = lambda: db
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_current_user] = lambda: user
        client = TestClient(app)
        applications = ApplicationsRepository(db)
        payload = {"domain": "TECH", "subdomain": "WEB"}

        created = client.post("/application", json=payload)
        self.assertEqual(created.status_code, 201, created.text)
        application_id = created.json()["id"]
        endpoint = f"/application/{application_id}"
        snapshot = applications.get_application(user.id, 2027, application_id)
        self.assertIsNotNone(snapshot)
        response = client.delete(endpoint)
        self.assertEqual(response.status_code, 204, response.text)
        self.assertEqual(response.content, b"")
        self.assertIsNone(applications.get_application(user.id, 2027, application_id))
        self.assertEqual(applications.get_applications_by_domain(2027, "TECH", "WEB"), [])
        self.assertEqual(client.delete(endpoint).status_code, 404)
        with self.assertRaises(ConditionFailedError):
            applications.mark_activity_started(user.id, 2027, application_id)

        # Re-selection is allowed, but a subsequently started operation must
        # defeat deletion even when the caller holds a pre-start snapshot.
        self.assertEqual(client.post("/application", json=payload).status_code, 201)
        snapshot = applications.get_application(user.id, 2027, application_id)
        applications.mark_activity_started(user.id, 2027, application_id)
        with self.assertRaises(ConditionFailedError):
            applications.delete_unstarted_application(snapshot)
        self.assertEqual(client.delete(endpoint).status_code, 409)


class AdminDynamoDBTests(unittest.TestCase):
    """Exercise the HTTP layer, profile reservations and decision log together."""

    def setUp(self):
        self.db = self.enterContext(local_database())
        self.users = UsersRepository(self.db)
        self.applications = ApplicationsRepository(self.db)
        now = datetime.now(timezone.utc)
        self.admin = Admin(
            id="admin1", name="Admin", email="admin@vitstudent.ac.in",
            created_at=now, last_modified_at=now,
        )
        AdminsRepository(self.db).create_admin(self.admin)
        self.uid = self.admin.id
        app = create_app()
        app.dependency_overrides[get_database] = lambda: self.db
        app.dependency_overrides[get_settings] = lambda: Settings(
            _env_file=None, current_cycle=2026, enrollment_open=False,
            domain_selection_enabled=False,
        )
        app.dependency_overrides[get_token_claims] = lambda: FirebaseClaims(
            uid=self.uid, name=self.uid, email=f"{self.uid}@vitstudent.ac.in",
            picture=None, sign_in_provider="google.com",
        )
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.profile = {
            "name": "Student", "reg_no": "25BCE1234",
            "email": "student@vitstudent.ac.in", "mobile_no": "9876543210",
        }

    def request(self, method, path, payload=None, expected=200):
        response = self.client.request(method, path, json=payload)
        self.assertEqual(response.status_code, expected, response.text)
        return response.json() if response.content else None

    def test_health_checks_the_local_table(self):
        self.assertEqual(self.request("GET", "/health"), {"status": "ok", "database": "ok"})

    def test_user_identity_changes_are_atomic(self):
        profile = self.request("POST", "/admin/user", self.profile, 201)
        path = f"/admin/user/{profile['id']}"
        self.assertEqual(self.request("GET", path), profile)
        self.assertNotIn("firebase_uid", profile)
        self.request("POST", "/admin/user", self.profile, 409)
        # Bypass the legacy-profile scan to force a reservation conflict in DynamoDB.
        competing = self.users.get_user(profile["id"]).model_copy(update={
            "id": "racing-user", "reg_no": "25BCE5555",
        })
        with self.assertRaises(ConditionFailedError):
            self.users.create_user(competing, reserve_identity=True)
        self.assertIsNone(self.users.get_user("racing-user"))
        changes = {"reg_no": competing.reg_no, "email": "new@vitstudent.ac.in"}
        edited = self.request("PUT", path, changes)
        self.assertEqual(self.request("GET", path), edited)
        self.assertEqual(edited["email"], changes["email"])
        self.assertEqual(edited["reg_no"], changes["reg_no"])
        other = self.request("POST", "/admin/user", self.profile, 201)
        self.request("PUT", path, {"email": other["email"]}, 409)
        self.assertEqual(self.request("GET", "/admin/users?reg_no=25BCE5555")["items"], [edited])
        self.request("DELETE", path, expected=204)
        self.request("GET", path, expected=404)
        self.request("POST", "/admin/user", self.profile | changes, 201)

    def test_flags_and_application_review(self):
        self.assertIsNone(self.request("GET", "/config")["ongoing_cycle"])
        flags = {"current_cycle": 2027, "enrollment_open": True, "domain_selection_enabled": True}
        self.request("PUT", "/admin/flags", flags)
        self.assertEqual(self.request("GET", "/config")["ongoing_cycle"], 2027)
        self.request("POST", "/admin/domain", {"code": "TECH", "name": "Tech"}, 201)
        self.request("POST", "/admin/domain/TECH/subdomain/WEB", {"name": "Web"}, 201)
        profile = self.request("POST", "/admin/user", self.profile, 201)
        user_id = profile["id"]
        # Seed the existing sign-in link explicitly. An admin-created profile alone
        # cannot be used to sign in as an applicant.
        self.uid = "student"
        selection = {"domain": "TECH", "subdomain": "WEB"}
        self.request("POST", "/application", selection, 403)
        self.users.update_user(user_id, {
            "firebase_uid": self.uid, "username": self.uid,
            "GSI5PK": f"FIREBASE#{self.uid}", "GSI5SK": "PROFILE",
        })
        snapshot, revision = self.users.get_user_with_revision(user_id)
        application = self.request("POST", "/application", selection, 201)
        app_id = application["id"]
        self.assertEqual(application["cycle"], 2027)
        with self.assertRaises(ConditionFailedError):
            self.users.delete_profile(snapshot, revision)
        self.uid = self.admin.id
        self.request("DELETE", f"/admin/user/{user_id}", expected=409)
        root = "/admin/applications"
        path = f"{root}/{app_id}"
        review = self.request("GET", path)
        self.assertEqual(review["user"]["id"], user_id)
        self.assertNotIn("firebase_uid", review["user"])
        decision = {"status": "accepted", "expected_status": "in_progress"}
        self.request("PUT", path, decision)
        self.request("PUT", path, decision | {"status": "rejected"}, 409)
        for endpoint in (root, f"{root}/user/{user_id}", f"{root}/subdomain/WEB"):
            page = self.request("GET", f"{endpoint}?status=accepted")
            self.assertEqual([item["id"] for item in page["items"]], [app_id])
        accepted = self.applications.get_application(user_id, 2027, app_id)
        self.assertEqual(accepted.status, ApplicationStatus.ACCEPTED)
        self.assertEqual(self.applications.get_applications_by_domain(2027, "TECH", "WEB"), [accepted])
        self.assertEqual(self.applications.get_applications_by_status(2027, "accepted"), [accepted])
        self.assertEqual(self.applications.get_applications_by_status(2027, "in_progress"), [])
        history = self.db.query(f"CYCLE#2027#APPL#{app_id}", sk_begins_with="STATUS#")
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["admin_id"], self.admin.id)
        self.assertEqual(history[0]["from_status"], "in_progress")
        self.assertEqual(history[0]["to_status"], "accepted")
        self.assertEqual(history[0]["changed_at"], accepted.last_modified_at)

        self.request("PUT", "/admin/flags", {"current_cycle": 2028, "enrollment_open": False})
        config = self.request("GET", "/config")
        self.assertEqual(config["current_cycle"], 2028)
        self.assertIsNone(config["ongoing_cycle"])
        self.assertTrue(config["flags"]["domain_selection_enabled"])
        self.assertEqual(self.request("GET", root)["total"], 0)
        self.request("DELETE", f"/admin/user/{user_id}", expected=409)


if __name__ == "__main__":
    unittest.main()
