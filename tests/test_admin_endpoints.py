"""API tests for the admin round, question, and result endpoints."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from boto3.dynamodb.conditions import Attr, ConditionBase
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.admin_questions import router as questions_router
from app.api.admin_results import router as results_router
from app.api.admin_rounds import router as rounds_router
from app.api.admin_domains import router as domains_router
from app.auth.dependencies import FirebaseClaims, get_token_claims
from app.config import Settings, get_settings
from app.db import ConditionFailedError, Database
from app.db.models import Admin, Application, Domain, Subdomain, User
from app.db.repository import (
    AdminsRepository,
    ApplicationsRepository,
    DomainsRepository,
    ResultsRepository,
    UsersRepository,
)
from app.dependencies import get_database
from test_repositories import MemoryDatabase

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)

MCQ = {
    "type": "mcq",
    "question": "What is a stack?",
    "options": {"a": "LIFO", "b": "FIFO"},
    "correct": "a",
}


def _holds(item: dict | None, condition: ConditionBase) -> bool:
    """Evaluate a write condition against a stored (serialized) item."""
    expr = condition.get_expression()
    values = expr["values"]
    if expr["operator"] == "AND":
        return all(_holds(item, child) for child in values)
    if expr["operator"] == "attribute_exists":
        return item is not None and values[0].name in item
    if expr["operator"] == "=":
        return item is not None and item.get(values[0].name) == values[1]
    raise NotImplementedError(expr["operator"])


class ConditionalDatabase(MemoryDatabase):
    """In-memory database that also evaluates update and delete conditions."""

    def _check(self, pk, sk, condition):
        if condition is not None and not _holds(self.items.get((pk, sk)), condition):
            raise ConditionFailedError("Condition check failed")

    def update_item(self, pk, sk, updates, must_exist=True, condition=None):
        self._check(pk, sk, condition)
        return super().update_item(pk, sk, updates, must_exist)

    def delete_item(self, pk, sk, condition=None):
        self._check(pk, sk, condition)
        self.items.pop((pk, sk), None)


class AdminEndpointsTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.db = ConditionalDatabase()
        self.uid = "admin1"
        app = FastAPI()
        for router in (rounds_router, domains_router, questions_router, results_router):
            app.include_router(router)
        app.dependency_overrides[get_database] = lambda: self.db
        app.dependency_overrides[get_settings] = lambda: Settings(
            _env_file=None, current_cycle=2027
        )
        app.dependency_overrides[get_token_claims] = lambda: FirebaseClaims(
            uid=self.uid,
            email="admin@vitstudent.ac.in",
            name="Admin",
            picture=None,
            sign_in_provider="google.com",
            auth_time=1700000000,
        )
        self.app = app
        self.client = TestClient(app)
        # Mock Firebase Auth so create_user() works without a real Firebase project.
        # Each email resolves to a distinct, stable uid so created profiles keep the
        # same DynamoDB id as their Firebase identity (USER#<firebase_uid>).
        def _firebase_create_user(email=None, display_name=None, **kwargs):
            return SimpleNamespace(uid=str(email))

        self._firebase_patch = patch(
            "firebase_admin.auth.create_user",
            side_effect=_firebase_create_user,
        )
        self._firebase_patch.start()
        self.addCleanup(self._firebase_patch.stop)
        self._firebase_delete_patch = patch("firebase_admin.auth.delete_user")
        self._firebase_delete_patch.start()
        self.addCleanup(self._firebase_delete_patch.stop)
        self._seed()

    def _seed(self) -> None:
        stamps = {"created_at": NOW, "last_modified_at": NOW}
        AdminsRepository(self.db).create_admin(
            Admin(id="admin1", name="Admin", email="admin@vitstudent.ac.in", role="god", **stamps)
        )
        domains = DomainsRepository(self.db)
        domains.create_domain(Domain(code="TECH", name="Tech", **stamps))
        for code in ("CC", "WEB"):
            domains.create_subdomain(
                Subdomain(domain_code="TECH", code=code, name=code, **stamps)
            )
        users = UsersRepository(self.db)
        applications = ApplicationsRepository(self.db)
        applied = {"u1": ("CC", "WEB"), "u2": ("CC",), "u3": ("CC",)}
        for number, (user_id, codes) in enumerate(applied.items()):
            users.create_user(
                User(
                    id=user_id,
                    name=user_id,
                    reg_no=f"25BCE234{number}",
                    email=f"{user_id}@vitstudent.ac.in",
                    firebase_uid=user_id,
                    **stamps,
                )
            )
            for code in codes:
                applications.create_application(
                    Application(
                        id=f"{user_id}-{code}",
                        user_id=user_id,
                        cycle=2027,
                        domain_code="TECH",
                        subdomain_code=code,
                        **stamps,
                    )
                )

    def check(self, response, status, detail=None):
        self.assertEqual(response.status_code, status, response.text)
        if detail is not None:
            self.assertEqual(response.json()["detail"], detail)
        return response.json() if response.content else None

    def set_status(self, number, *statuses):
        for status in statuses:
            response = self.client.put(
                f"/admin/round/{number}", json={"status": status}
            )
            self.check(response, 200)

    def closed_round(self, number=1):
        self.check(self.client.post(f"/admin/round/{number}"), 201)
        self.set_status(number, "active", "closed")

    def post_score(self, application_id, score, number=1):
        return self.client.post(
            f"/admin/results/round/{number}/application/{application_id}",
            json={"user_id": application_id.split("-")[0], "score": score},
        )


class DatabaseUpdateTests(unittest.TestCase):
    def test_condition_values_do_not_overwrite_updated_values(self):
        env = {
            "AWS_ACCESS_KEY_ID": "test",
            "AWS_SECRET_ACCESS_KEY": "test",
            "AWS_REGION": "us-east-1",
            "DYNAMODB_TABLE_NAME": "test",
            "DYNAMODB_ENDPOINT_URL": "http://localhost:1",
        }
        with (
            patch.dict("os.environ", env),
            patch("botocore.endpoint.Endpoint.make_request") as send,
        ):
            send.return_value = (Mock(status_code=200), {})
            Database().update_item(
                "pk", "sk", {"status": "qualified"}, condition=Attr("score").eq(7)
            )
        body = json.loads(send.call_args.args[1]["body"])
        self.assertCountEqual(
            body["ExpressionAttributeValues"].values(), [{"S": "qualified"}, {"N": "7"}]
        )


class AdminAccessTests(AdminEndpointsTestCase):
    def test_every_route_rejects_non_admins(self):
        calls = [
            (method, path.replace("{id}", "1").replace("{round_id}", "1"))
            for path, operations in self.app.openapi()["paths"].items()
            for method in operations
        ]
        self.assertEqual(len(calls), 23)
        self.uid = "stranger"
        for method, path in calls:
            with self.subTest(method=method, path=path):
                response = self.client.request(method, path)
                self.check(response, 403, "not_listed")

        del self.app.dependency_overrides[get_token_claims]
        for method, path in calls:
            with self.subTest(method=method, path=path, token=None):
                response = self.client.request(method, path)
                self.check(response, 401, "missing_token")


class AdminDomainTests(AdminEndpointsTestCase):
    def test_list_create_get_and_update_domains(self):
        listed = self.check(self.client.get("/admin/domains"), 200)
        self.assertEqual([domain["code"] for domain in listed], ["TECH"])
        self.assertEqual(
            [subdomain["code"] for subdomain in listed[0]["subdomains"]],
            ["CC", "WEB"],
        )

        created = self.check(
            self.client.post(
                "/admin/domain",
                json={"code": "DESIGN", "name": "Design", "desc": "Visual"},
            ),
            201,
        )
        self.assertEqual(created["code"], "DESIGN")
        self.assertTrue(created["created_at"])
        self.assertTrue(created["last_modified_at"])
        self.check(
            self.client.post(
                "/admin/domain", json={"code": "DESIGN", "name": "Duplicate"}
            ),
            409,
            "domain_already_exists",
        )

        fetched = self.check(self.client.get("/admin/domain/DESIGN"), 200)
        self.assertEqual(fetched["code"], "DESIGN")
        self.assertEqual(fetched["subdomains"], [])
        updated = self.check(
            self.client.put(
                "/admin/domain/DESIGN", json={"name": "Product Design", "desc": "UX"}
            ),
            200,
        )
        self.assertEqual(updated["name"], "Product Design")
        self.assertEqual(updated["created_at"], created["created_at"])
        self.assertNotEqual(updated["last_modified_at"], created["last_modified_at"])
        self.check(self.client.delete("/admin/domain/DESIGN"), 204)
        self.check(self.client.get("/admin/domain/DESIGN"), 404, "domain_not_found")

    def test_subdomain_crud_and_domain_delete_requires_no_children(self):
        created = self.check(
            self.client.post(
                "/admin/domain/TECH/subdomain/AI", json={"name": "AI", "desc": "ML"}
            ),
            201,
        )
        self.assertEqual(
            (created["domain_code"], created["code"]), ("TECH", "AI")
        )
        self.check(
            self.client.post(
                "/admin/domain/TECH/subdomain/AI", json={"name": "Duplicate"}
            ),
            409,
            "subdomain_already_exists",
        )
        self.check(self.client.delete("/admin/domain/TECH"), 409, "domain_has_subdomains")
        self.assertEqual(
            self.check(self.client.get("/admin/domain/TECH"), 200)["subdomains"][-1]["code"],
            "WEB",
        )
        self.assertEqual(
            self.check(self.client.get("/admin/domain/TECH/subdomain/AI"), 200), created
        )

        updated = self.check(
            self.client.put(
                "/admin/domain/TECH/subdomain/AI",
                json={"name": "Artificial Intelligence", "desc": "Updated"},
            ),
            200,
        )
        self.assertEqual(updated["name"], "Artificial Intelligence")
        self.assertEqual(updated["created_at"], created["created_at"])

        self.check(self.client.delete("/admin/domain/TECH/subdomain/AI"), 204)
        self.check(self.client.get("/admin/domain/TECH/subdomain/AI"), 404, "subdomain_not_found")
        self.check(
            self.client.post(
                "/admin/domain/DESIGN/subdomain/UX", json={"name": "User Experience"}
            ),
            404,
            "domain_not_found",
        )

    def test_domain_and_subdomain_not_found_and_payload_validation(self):
        self.check(self.client.post("/admin/domain", json={"code": "A/B", "name": "Bad"}), 422)
        self.check(self.client.get("/admin/domain/MISSING"), 404, "domain_not_found")
        self.check(
            self.client.put("/admin/domain/MISSING", json={"name": "Missing"}),
            404,
            "domain_not_found",
        )
        self.check(self.client.delete("/admin/domain/MISSING"), 404, "domain_not_found")
        self.check(
            self.client.get("/admin/domain/TECH/subdomain/MISSING"),
            404,
            "subdomain_not_found",
        )
        self.check(
            self.client.put(
                "/admin/domain/TECH/subdomain/MISSING", json={"name": "Missing"}
            ),
            404,
            "subdomain_not_found",
        )
        self.check(
            self.client.delete("/admin/domain/TECH/subdomain/MISSING"),
            404,
            "subdomain_not_found",
        )
        self.check(
            self.client.post("/admin/domain", json={"code": "BAD#CODE", "name": "Bad"}),
            422,
        )
        self.check(self.client.post("/admin/domain", json={"code": "TECH"}), 422)
        self.check(
            self.client.post(
                "/admin/domain/TECH/subdomain/AI", json={"name": "   "}
            ),
            422,
        )


    def test_subdomain_path_cannot_be_blank_or_normalized_to_another_code(self):
        for invalid in ("%20", "%20WEB", "WEB%20", "%2E", "%2E%2E"):
            path = f"/admin/domain/TECH/subdomain/{invalid}"
            self.check(self.client.post(path, json={"name": "Invalid"}), 422)

    def test_shared_codes_and_deleting_referenced_subdomains_are_blocked(self):
        self.check(self.client.post("/admin/domain", json={"code": "DESIGN", "name": "Design"}), 201)
        self.check(self.client.post("/admin/domain/DESIGN/subdomain/WEB", json={"name": "Web"}),
                   409, "subdomain_already_exists")
        self.check(self.client.delete("/admin/domain/TECH/subdomain/WEB"), 409, "subdomain_in_use")
        path = "/admin/domain/TECH/subdomain/QONLY"
        self.check(self.client.post(path, json={"name": "Quiz"}), 201)
        self.check(self.client.post("/admin/round/1"), 201)
        self.check(self.client.post("/admin/question", json={**MCQ, "round": 1, "subdomain": "QONLY"}), 201)
        self.check(self.client.delete(path), 409, "subdomain_in_use")
        self.check(self.client.get(path), 200)


class AdminRoundTests(AdminEndpointsTestCase):
    def test_concurrent_activation_reserves_only_one_slot(self):
        for number in (1, 2):
            self.check(self.client.post(f"/admin/round/{number}"), 201)
        write = self.db.transact_write

        def activate_second(actions):
            with patch.object(self.db, "transact_write", side_effect=write):
                self.set_status(2, "active")
            write(actions)

        with patch.object(self.db, "transact_write", side_effect=activate_second):
            self.check(self.client.put("/admin/round/1", json={"status": "active"}), 409, "round_changed")
        rounds = self.check(self.client.get("/admin/rounds"), 200)
        self.assertEqual([r["status"] for r in rounds], ["draft", "active"])
        self.set_status(2, "closed")
        self.set_status(1, "active")

    def test_create_get_and_list(self):
        self.assertEqual(self.check(self.client.get("/admin/rounds"), 200), [])
        created = self.check(self.client.post("/admin/round/1"), 201)
        self.assertEqual(
            (created["cycle"], created["number"], created["status"]), (2027, 1, "draft")
        )
        self.check(self.client.post("/admin/round/1"), 409, "round_already_exists")
        self.check(self.client.post("/admin/round/2"), 201)
        self.assertEqual(self.check(self.client.get("/admin/round/1"), 200), created)
        listed = self.check(self.client.get("/admin/rounds"), 200)
        self.assertEqual([item["number"] for item in listed], [1, 2])
        self.check(self.client.get("/admin/round/9"), 404, "round_not_found")
        self.check(self.client.get("/admin/round/0"), 422)

    def test_status_transitions(self):
        self.client.post("/admin/round/1")
        self.client.post("/admin/round/2")

        def put(number, status):
            return self.client.put(f"/admin/round/{number}", json={"status": status})

        self.check(put(1, "closed"), 409, "invalid_status_transition")
        self.check(put(1, "active"), 200)
        self.check(put(1, "active"), 200)
        self.check(put(1, "draft"), 409, "invalid_status_transition")
        self.check(put(2, "active"), 409, "another_round_active")
        self.check(put(1, "closed"), 200)
        self.check(put(1, "draft"), 409, "invalid_status_transition")
        self.check(put(2, "active"), 200)
        self.check(put(1, "active"), 409, "another_round_active")
        self.check(put(2, "closed"), 200)
        self.assertEqual(self.check(put(1, "active"), 200)["status"], "active")
        self.check(put(9, "active"), 404, "round_not_found")
        self.check(put(1, "paused"), 422)

    def test_delete(self):
        self.client.post("/admin/round/1")
        question = self.check(
            self.client.post(
                "/admin/question", json={**MCQ, "round": 1, "subdomain": "CC"}
            ),
            201,
        )
        self.check(self.client.delete("/admin/round/1"), 409, "round_has_questions")
        url = f"/admin/question/{question['id']}?round=1&subdomain=CC"
        self.check(self.client.delete(url), 204)
        self.check(self.client.delete("/admin/round/1"), 204)
        self.check(self.client.delete("/admin/round/1"), 404, "round_not_found")
        self.closed_round()
        self.check(self.client.delete("/admin/round/1"), 409, "round_not_draft")


class AdminQuestionTests(AdminEndpointsTestCase):
    def setUp(self):
        super().setUp()
        self.client.post("/admin/round/1")
        self.client.post("/admin/round/2")

    def create(self, round_=1, subdomain="CC", **changes):
        return self.client.post(
            "/admin/question",
            json={**MCQ, "round": round_, "subdomain": subdomain, **changes},
        )

    def test_create_and_get(self):
        created = self.check(self.create(), 201)
        self.assertEqual(created["correct"], "a")
        self.assertEqual(
            (created["round_number"], created["subdomain_code"]), (1, "CC")
        )
        url = f"/admin/question/{created['id']}"
        self.assertEqual(
            self.check(self.client.get(f"{url}?round=1&subdomain=CC"), 200), created
        )
        self.check(
            self.client.get(f"{url}?round=1&subdomain=WEB"), 404, "question_not_found"
        )
        self.check(self.client.get(url), 422)

    def test_create_validation(self):
        self.check(self.create(round_=9), 404, "round_not_found")
        self.check(self.create(subdomain="NOPE"), 404, "subdomain_not_found")
        self.check(self.create(correct="z"), 422)
        self.check(self.create(options={"a": "only"}), 422)
        self.check(self.create(timed=True), 422)
        self.check(self.create(type="subjective"), 422)
        self.check(self.create(question="   "), 422)
        self.check(self.create(id="mine"), 422)
        self.check(self.create(type="subjective", options=None, correct=None), 201)

    def test_list_and_filters(self):
        for round_, subdomain in ((1, "CC"), (1, "WEB"), (2, "CC")):
            self.check(self.create(round_, subdomain), 201)

        def listed(query=""):
            items = self.check(self.client.get(f"/admin/questions{query}"), 200)
            return [(item["round_number"], item["subdomain_code"]) for item in items]

        self.assertEqual(listed(), [(1, "CC"), (1, "WEB"), (2, "CC")])
        self.assertEqual(listed("?round=1"), [(1, "CC"), (1, "WEB")])
        self.assertEqual(listed("?subdomain=CC"), [(1, "CC"), (2, "CC")])
        self.assertEqual(listed("?round=2&subdomain=WEB"), [])

    def test_update(self):
        created = self.check(self.create(timed=True, time_seconds=30), 201)
        url = f"/admin/question/{created['id']}?round=1&subdomain=CC"
        updated = self.check(
            self.client.put(url, json={"type": "subjective", "question": "Why?"}), 200
        )
        self.assertEqual(updated["created_at"], created["created_at"])
        self.assertEqual(self.check(self.client.get(url), 200), updated)
        self.assertIsNone(updated["options"])
        self.assertFalse(updated["timed"])
        self.check(self.client.put(url, json={**MCQ, "correct": "z"}), 422)
        self.check(self.client.put(url, json={**MCQ, "round": 2}), 422)
        missing = "/admin/question/nope?round=1&subdomain=CC"
        self.check(self.client.put(missing, json=MCQ), 404, "question_not_found")

    def test_delete_only_in_draft(self):
        created = self.check(self.create(), 201)
        url = f"/admin/question/{created['id']}?round=1&subdomain=CC"
        missing = "/admin/question/nope?round=1&subdomain=CC"
        self.check(self.client.delete(missing), 404, "question_not_found")
        self.set_status(1, "active")
        self.check(self.client.delete(url), 409, "round_not_draft")
        self.check(self.client.get(url), 200)


class AdminResultTests(AdminEndpointsTestCase):
    def cutoff(self, value, subdomain="CC"):
        return self.client.post(
            "/admin/results/round/1/apply-cutoff",
            json={"subdomain": subdomain, "cutoff": value},
        )

    def statuses(self):
        items = self.check(self.client.get("/admin/results/round/1"), 200)
        return {item["application_id"]: item["status"] for item in items}

    def test_scores_require_active_round_and_cutoff_requires_closed_round(self):
        self.check(self.post_score("u1-CC", 5), 404, "round_not_found")
        self.client.post("/admin/round/1")
        self.check(self.post_score("u1-CC", 5), 409, "round_not_closed")
        self.set_status(1, "active")
        self.check(self.post_score("u1-CC", 5), 200)
        self.check(self.cutoff(5), 409, "round_not_closed")

    def test_post_result_validation(self):
        self.closed_round()
        self.check(self.post_score("u1-NOPE", 5), 404, "application_not_found")
        url = "/admin/results/round/1/application/u1-CC"
        wrong_owner = self.client.post(url, json={"user_id": "u2", "score": 5})
        self.check(wrong_owner, 404, "application_not_found")
        self.check(self.post_score("u1-CC", -1), 422)
        self.check(self.post_score("u1-CC", 10000), 422)
        with_status = {"user_id": "u1", "score": 5, "status": "qualified"}
        self.check(self.client.post(url, json=with_status), 422)

    def test_ambiguous_score_cannot_be_read_or_changed_through_a_filter(self):
        self.closed_round()
        self.check(self.post_score("u1-CC", 8), 200)
        self.check(self.post_score("u3-CC", 6), 200)
        ApplicationsRepository(self.db).create_application(Application(
            id="u1-CC", user_id="u2", cycle=2027, domain_code="TECH", subdomain_code="WEB",
            created_at=NOW, last_modified_at=NOW,
        ))
        url = "/admin/results/round/1"
        with patch.object(self.db, "transact_write", wraps=self.db.transact_write) as write:
            for path in (url, f"{url}/user/u1", f"{url}/user/u2"):
                self.check(self.client.get(path), 409, "ambiguous_application_id")
            for owner, score in (("u1", 8), ("u2", 1)):
                response = self.client.post(
                    f"{url}/application/u1-CC", json={"user_id": owner, "score": score}
                )
                self.check(response, 409, "ambiguous_application_id")
            for subdomain in ("CC", "WEB"):
                self.check(self.cutoff(7, subdomain), 409, "ambiguous_application_id")
        # In particular, no cutoff marker was written and no other scores changed.
        write.assert_not_called()
        other, = self.check(self.client.get(f"{url}/user/u3"), 200)
        self.assertEqual((other["application_id"], other["status"]), ("u3-CC", "pending"))

    def test_application_ids_are_scoped_to_the_current_cycle(self):
        self.closed_round()
        ApplicationsRepository(self.db).create_application(Application(
            id="u1-CC", user_id="u2", cycle=2026, domain_code="TECH", subdomain_code="WEB",
            created_at=NOW, last_modified_at=NOW,
        ))
        self.check(self.post_score("u1-CC", 8), 200)
        self.assertEqual(self.check(self.cutoff(7), 200)["qualified"], 1)
        url = "/admin/results/round/1"
        row, = self.check(self.client.get(url), 200)
        self.assertEqual((row["user_id"], row["status"]), ("u1", "qualified"))
        self.assertEqual(self.check(self.client.get(f"{url}/user/u1"), 200), [row])
        self.assertEqual(self.check(self.client.get(f"{url}/user/u2"), 200), [])

    def test_leaderboard_uses_exact_scores(self):
        self.closed_round()
        for application_id, score in (("u1-CC", 8.04), ("u2-CC", 10), ("u3-CC", 8.01)):
            self.check(self.post_score(application_id, score), 200)
        items = self.check(self.client.get("/admin/results/round/1"), 200)
        self.assertEqual(
            [(item["user_id"], item["score"]) for item in items],
            [("u2", 10), ("u1", 8.04), ("u3", 8.01)],
        )
        self.assertEqual({item["status"] for item in items}, {"pending"})
        self.check(self.client.get("/admin/results/round/9"), 404, "round_not_found")

    def test_result_names_follow_current_profiles_and_use_one_batch(self):
        self.closed_round()
        users = UsersRepository(self.db)
        users.update_user("u1", {"name": "Asha Kumar"})
        users.update_user("u2", {"name": "Dev Sen"})
        saved = self.check(self.post_score("u1-CC", 8), 200)
        self.assertEqual(saved["applicant_name"], "Asha Kumar")
        self.assertIsNone(saved["cutoff"])
        self.check(self.post_score("u1-WEB", 7), 200)
        self.check(self.post_score("u2-CC", 9), 200)
        users.update_user("u1", {"name": "Asha Rao"})
        url = "/admin/results/round/1"
        with patch.object(self.db, "batch_get", wraps=self.db.batch_get) as batch:
            rows = self.check(self.client.get(url), 200)
        batch.assert_called_once()
        self.assertEqual(
            [(row["application_id"], row["applicant_name"]) for row in rows],
            [("u2-CC", "Dev Sen"), ("u1-CC", "Asha Rao"), ("u1-WEB", "Asha Rao")],
        )
        own = self.check(self.client.get(f"{url}/user/u1"), 200)
        self.assertEqual([row["applicant_name"] for row in own], ["Asha Rao", "Asha Rao"])
        for row in [saved, *rows, *own]:
            self.assertFalse({"email", "firebase_uid", "reg_no", "mobile_no"} & row.keys())

    def test_orphaned_results_keep_scores_without_guessing_names(self):
        self.closed_round()
        self.db.delete_item("USER#u1", "PROFILE")
        saved = self.check(self.post_score("u1-CC", 8), 200)
        self.assertIsNone(saved["applicant_name"])
        self.check(self.post_score("u2-CC", 7), 200)
        self.db.delete_item("USER#u2", "CYCLE#2027#APPL#u2-CC")
        no_profile, no_application = self.check(self.client.get("/admin/results/round/1"), 200)
        self.assertEqual((no_profile["user_id"], no_profile["score"]), ("u1", 8))
        self.assertIsNone(no_profile["applicant_name"])
        self.assertEqual(no_application["score"], 7)
        self.assertIsNone(no_application["user_id"])
        self.assertIsNone(no_application["applicant_name"])

    def test_cutoff_is_specific_to_the_decision_and_clears_on_correction(self):
        self.closed_round()
        self.check(self.post_score("u1-CC", 8), 200)
        self.check(self.post_score("u1-WEB", 9), 200)
        url = "/admin/results/round/1"
        self.check(self.cutoff(7.5), 200)
        self.check(self.cutoff(9.5, "WEB"), 200)
        for path in (url, f"{url}/user/u1"):
            rows = self.check(self.client.get(path), 200)
            self.assertEqual(
                {row["subdomain_code"]: (row["cutoff"], row["status"]) for row in rows},
                {"CC": (7.5, "qualified"), "WEB": (9.5, "disqualified")},
            )
        self.assertIsNone(self.check(self.post_score("u1-CC", 6), 200)["cutoff"])
        rows = self.check(self.client.get(url), 200)
        self.assertEqual({row["subdomain_code"]: row["cutoff"] for row in rows}, {"CC": None, "WEB": 9.5})
        self.check(self.cutoff(0), 200)
        rows = self.check(self.client.get(url), 200)
        self.assertEqual({row["subdomain_code"]: row["cutoff"] for row in rows}, {"CC": 0, "WEB": 9.5})

    def test_legacy_decisions_have_no_inferred_cutoff(self):
        self.closed_round()
        self.check(self.post_score("u1-CC", 8), 200)
        self.db.update_item("CYCLE#2027#ROUND#01", "RESULT#u1-CC", {"status": "qualified"})
        row, = self.check(self.client.get("/admin/results/round/1"), 200)
        self.assertEqual(row["status"], "qualified")
        self.assertIsNone(row["cutoff"])

    def test_cutoff_is_inclusive_and_scoped_to_subdomain(self):
        self.closed_round()
        for application_id, score in (("u1-CC", 7), ("u2-CC", 6.9), ("u1-WEB", 1)):
            self.check(self.post_score(application_id, score), 200)
        body = self.check(self.cutoff(7), 200)
        self.assertEqual(
            (body["qualified"], body["disqualified"], body["skipped"]), (1, 1, 0)
        )
        self.assertEqual(
            self.statuses(),
            {"u1-CC": "qualified", "u2-CC": "disqualified", "u1-WEB": "pending"},
        )
        self.check(self.cutoff(5), 200)
        self.assertEqual(self.statuses()["u2-CC"], "qualified")
        self.check(self.cutoff(5, "NOPE"), 404, "subdomain_not_found")

    def test_correcting_a_score_resets_it_to_pending(self):
        self.closed_round()
        first = self.check(self.post_score("u1-CC", 3), 200)
        self.check(self.cutoff(7), 200)
        self.assertEqual(self.statuses(), {"u1-CC": "disqualified"})
        second = self.check(self.post_score("u1-CC", 9), 200)
        self.assertEqual((second["score"], second["status"]), (9, "pending"))
        self.assertEqual(second["created_at"], first["created_at"])
        self.assertEqual(self.statuses(), {"u1-CC": "pending"})

    def test_resubmitting_unchanged_score_keeps_decision_and_timestamps(self):
        self.closed_round()
        initial = self.check(self.post_score("u1-CC", 8), 200)
        self.assertEqual(self.check(self.post_score("u1-CC", 8), 200), initial)
        self.check(self.cutoff(7.5), 200)
        decided, = self.check(self.client.get("/admin/results/round/1"), 200)
        self.assertEqual((decided["status"], decided["cutoff"]), ("qualified", 7.5))
        with patch.object(self.db, "transact_write", wraps=self.db.transact_write) as write:
            repeated = self.check(self.post_score("u1-CC", 8.0), 200)
        self.assertEqual(repeated, decided)
        write.assert_not_called()

    def test_cutoff_skips_score_changed_while_running(self):
        self.closed_round()
        self.check(self.post_score("u1-CC", 3), 200)
        stale = ResultsRepository(self.db).get_latest_results_for_round(2027, 1)
        self.check(self.post_score("u1-CC", 9), 200)
        with patch.object(
            ResultsRepository, "get_latest_results_for_round", return_value=stale
        ):
            body = self.check(self.cutoff(7), 200)
        self.assertEqual((body["disqualified"], body["skipped"]), (0, 1))
        self.assertEqual(self.statuses(), {"u1-CC": "pending"})

    def test_user_results_cover_only_that_round_and_user(self):
        self.closed_round(1)
        self.closed_round(2)
        for application_id, number in (
            ("u1-CC", 1),
            ("u1-WEB", 1),
            ("u1-CC", 2),
            ("u2-CC", 1),
        ):
            self.check(self.post_score(application_id, 5, number), 200)
        url = "/admin/results/round/1/user"
        items = self.check(self.client.get(f"{url}/u1"), 200)
        self.assertEqual(len(items), 2)
        self.assertEqual({item["subdomain_code"] for item in items}, {"CC", "WEB"})
        self.assertEqual(self.check(self.client.get(f"{url}/u3"), 200), [])
        self.check(self.client.get(f"{url}/nope"), 404, "user_not_found")


if __name__ == "__main__":
    unittest.main()
