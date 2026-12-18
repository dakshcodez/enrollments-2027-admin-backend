"""Tests for admin access to preloaded and linked student profiles."""

from unittest.mock import patch

from app.api.admin_users import router
from app.auth.dependencies import get_token_claims
from app.db import DatabaseError
from app.db.models import Application
from app.db.repository import ApplicationsRepository, UsersRepository
from test_admin_endpoints import NOW, AdminEndpointsTestCase

STUDENT = {
    "name": "Asha Kumar",
    "reg_no": "25BCE1234",
    "email": "asha@vitstudent.ac.in",
    "mobile_no": "9876543210",
}

ROUTES = (
    ("GET", "/admin/users", None),
    ("POST", "/admin/user", STUDENT),
    ("GET", "/admin/user/u1", None),
    ("PUT", "/admin/user/u1", {"name": "Changed"}),
    ("DELETE", "/admin/user/u1", None),
)


class AdminUserTests(AdminEndpointsTestCase):
    def setUp(self):
        super().setUp()
        self.app.include_router(router)
        self.users = UsersRepository(self.db)

    def create(self, **changes):
        return self.check(self.client.post("/admin/user", json=STUDENT | changes), 201)

    def application(self, user_id, cycle=2027):
        return ApplicationsRepository(self.db).create_application(
            Application(
                id="application",
                user_id=user_id,
                cycle=cycle,
                domain_code="TECH",
                subdomain_code="CC",
                created_at=NOW,
                last_modified_at=NOW,
            ),
            require_user=True,
        )

    def test_authentication_and_admin_required_on_all_routes(self):
        self.uid = "stranger"
        for status, detail in ((403, "not_listed"), (401, "missing_token")):
            if status == 401:
                del self.app.dependency_overrides[get_token_claims]
            for method, path, data in ROUTES:
                with self.subTest(method=method, path=path, status=status):
                    self.check(self.client.request(method, path, json=data), status, detail)

    def test_create_read_edit_delete_and_reuse(self):
        student = self.create(name="  Asha Kumar ", reg_no=" 25bce1234 ")
        self.assertEqual({k: student[k] for k in STUDENT}, STUDENT)
        self.assertIsNone(student["username"])
        self.assertNotIn("firebase_uid", student)
        user_id = student["id"]
        path = f"/admin/user/{user_id}"
        self.assertIsNone(self.users.get_user(user_id).firebase_uid)
        self.assertNotIn("GSI5PK", self.db.items[(f"USER#{user_id}", "PROFILE")])
        self.assertEqual(self.check(self.client.get(path), 200), student)
        changes = {"mobile_no": "+919878981010", "name": "Asha K."}
        updated = self.check(self.client.put(path, json=changes), 200)
        self.assertEqual(updated["created_at"], student["created_at"])
        self.assertEqual({k: updated[k] for k in STUDENT}, STUDENT | changes)
        self.assertEqual(self.check(self.client.get(path), 200), updated)
        self.check(self.client.delete(path), 204)
        for method, data in (("GET", None), ("PUT", changes), ("DELETE", None)):
            self.check(self.client.request(method, path, json=data), 404, "user_not_found")
        self.assertNotEqual(self.create()["id"], user_id)

    def test_profile_edits_preserve_auth_and_hide_firebase_uid(self):
        self.users.update_user("u1", {"username": "Sam"})
        response = self.check(self.client.put("/admin/user/u1", json=STUDENT), 200)
        self.assertEqual(response["username"], "Sam")
        self.assertNotIn("firebase_uid", response)
        self.assertEqual(self.users.get_user_by_firebase_uid("u1").name, STUDENT["name"])
        self.assertNotIn("firebase_uid", self.check(self.client.get("/admin/user/u1"), 200))
        profiles = self.users.get_users_by_ids({"u1", "u2", "missing"})
        self.assertEqual(set(profiles), {"u1", "u2"})

    def test_profile_filters_search_and_pagination(self):
        student = self.create()
        page = self.check(self.client.get("/admin/users?page_size=2"), 200)
        self.assertEqual([u["id"] for u in page["items"]], [student["id"], "u1"])
        self.assertEqual(page["total"], 4)
        self.assertEqual(page["total_pages"], 2)
        self.assertTrue(all("firebase_uid" not in user for user in page["items"]))
        page = self.check(self.client.get("/admin/users?page=2&page_size=2"), 200)
        self.assertEqual([u["id"] for u in page["items"]], ["u2", "u3"])
        self.assertEqual((page["page"], page["page_size"]), (2, 2))
        for params in (
            {"q": " kumAR "},
            {"q": "98765"},
            {"q": "asha@"},
            {"q": "25bce12"},
            {"reg_no": "25bce1234"},
            {"email": "ASHA@vitstudent.ac.in"},
        ):
            with self.subTest(params=params):
                page = self.check(self.client.get("/admin/users", params=params), 200)
                self.assertEqual(page["items"], [student])
                self.assertEqual(page["total"], 1)
        params = {"q": "u3", "reg_no": STUDENT["reg_no"]}
        page = self.check(self.client.get("/admin/users", params=params), 200)
        self.assertEqual((page["items"], page["total"], page["total_pages"]), ([], 0, 0))
        for query in ("page=0", "page_size=0", "page_size=101", "email=bad", "reg_no=ABC"):
            self.check(self.client.get(f"/admin/users?{query}"), 422)

    def test_invalid_payloads(self):
        for key in STUDENT:
            payload = STUDENT.copy()
            del payload[key]
            self.check(self.client.post("/admin/user", json=payload), 422)
            self.check(self.client.put("/admin/user/u1", json={key: None}), 422)
        self.check(self.client.put("/admin/user/u1", json={}), 422)
        for changes in (
            {"name": " "},
            {"reg_no": "25BCE1"},
            {"email": "invalid"},
            {"mobile_no": "123456789"},
            {"mobile_no": "123abc7890"},
            {"mobile_no": 9876543210},
            {"username": "student"},
            {"firebase_uid": "firebase"},
            {"id": "somebody"},
        ):
            with self.subTest(changes=changes):
                self.check(self.client.post("/admin/user", json=STUDENT | changes), 422)
                self.check(self.client.put("/admin/user/u1", json=changes), 422)

    def test_duplicates_in_preloaded_users_and_edited_profiles(self):
        student = self.create()
        path = f"/admin/user/{student['id']}"
        for duplicate in ({"reg_no": "25bce2340"}, {"email": "U1@vitstudent.ac.in"}):
            self.check(
                self.client.post("/admin/user", json=STUDENT | duplicate),
                409,
                "user_already_exists",
            )
            self.check(self.client.put(path, json=duplicate), 409, "user_already_exists")
        self.assertEqual(self.check(self.client.get(path), 200), student)
        changes = {"reg_no": "25BCE1122", "email": "changed@vitstudent.ac.in"}
        self.check(self.client.put(path, json=changes), 200)
        self.create()  # The original email and registration number were released.

    def test_identity_reservations_reject_concurrent_duplicates_atomically(self):
        first = self.create()
        second = self.create(reg_no="25BCE5555", email="second@vitstudent.ac.in")
        second_path = f"/admin/user/{second['id']}"
        before = self.db.items.copy()
        # Simulate a stale scan that missed the first transaction.
        with patch.object(UsersRepository, "get_users", return_value=[]):
            for change in ({"reg_no": "25BCE0001"}, {"email": "other@vitstudent.ac.in"}):
                self.check(self.client.post("/admin/user", json=STUDENT | change), 409)
            change = {"email": first["email"].upper(), "reg_no": "25BCE0002"}
            self.check(self.client.put(second_path, json=change), 409, "user_update_conflict")
        self.assertEqual(self.db.items, before)

    def test_delete_blocked_by_any_cycle(self):
        self.check(self.client.delete("/admin/user/u1"), 409, "user_has_applications")
        user_id = self.create()["id"]
        self.application(user_id, cycle=2026)
        self.check(
            self.client.delete(f"/admin/user/{user_id}"), 409, "user_has_applications"
        )
        self.assertIsNotNone(self.users.get_user(user_id))

    def test_application_arriving_during_delete_preserves_profile(self):
        user_id = self.create()["id"]

        def race(uid):
            self.application(uid)
            return False

        with patch.object(ApplicationsRepository, "has_applications_for_user", side_effect=race):
            self.check(
                self.client.delete(f"/admin/user/{user_id}"), 409, "user_delete_conflict"
            )
        self.assertIsNotNone(self.users.get_user(user_id))
        self.assertTrue(ApplicationsRepository(self.db).has_applications_for_user(user_id))

    def test_storage_errors_are_sanitized(self):
        with patch.object(self.db, "scan", side_effect=DatabaseError("private error")):
            self.check(self.client.get("/admin/users"), 503, "database_unavailable")
        with patch.object(self.db, "transact_write", side_effect=DatabaseError("private")):
            self.check(
                self.client.post("/admin/user", json=STUDENT), 503, "database_unavailable"
            )
