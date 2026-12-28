"""Headless service/API tests for manager user deletion and deactivation.

Run with either ``python3 -m pytest tests/`` or
``python3 -m unittest discover -s tests``. No PySide6 required: only the
core service layer, SQLite storage, and the transport-independent Api.
"""

from __future__ import annotations

import pathlib
import re
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from database import Database  # noqa: E402
from server import Api  # noqa: E402
from service import PermissionDenied, QanunError, Service  # noqa: E402


class UserManagementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = pathlib.Path(self.tmp.name) / "qanun.db"
        self.db = Database(self.db_path)
        self.svc = Service(self.db)
        self.manager = self.svc.auth_admin_setup("boss", "boss123", "مدیر")

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def make_staff(self, username="ali", password="ali12345", role="pharmacist"):
        return self.svc.users_create(
            self.manager, username, password, "کارمند", role)

    def test_hard_delete_never_used_account(self):
        uid = self.make_staff()
        result = self.svc.users_delete(self.manager, uid)
        self.assertEqual(result["outcome"], "deleted")
        self.assertEqual(self.svc.users_list(self.manager), [])
        with self.assertRaises(QanunError):
            self.svc.auth_login("ali", "ali12345")
        # Username is free again after a hard delete.
        self.make_staff()

    def test_delete_with_history_deactivates_and_preserves_audit(self):
        uid = self.make_staff()
        self.svc.auth_login("ali", "ali12345")  # writes audit history
        result = self.svc.users_delete(self.manager, uid)
        self.assertEqual(result["outcome"], "deactivated")
        rows = self.svc.users_list(self.manager)
        self.assertEqual(rows[0]["is_active"], 0)
        self.assertTrue(rows[0]["has_history"])
        with self.db.read() as conn:
            audits = conn.execute(
                "SELECT COUNT(*) FROM audit_events WHERE actor_id=?",
                (uid,)).fetchone()[0]
        self.assertGreater(audits, 0)
        # Generic error, identical to a wrong password.
        with self.assertRaises(QanunError) as denied:
            self.svc.auth_login("ali", "ali12345")
        with self.assertRaises(QanunError) as wrong:
            self.svc.auth_login("ali", "wrong-password")
        self.assertEqual(str(denied.exception), str(wrong.exception))
        # Second delete is an idempotent no-op.
        self.assertEqual(
            self.svc.users_delete(self.manager, uid)["outcome"],
            "already_inactive")

    def test_deactivate_reactivate_round_trip(self):
        uid = self.make_staff()
        changed = self.svc.users_set_active(self.manager, uid, False)
        self.assertTrue(changed["changed"])
        self.assertFalse(self.svc.users_set_active(self.manager, uid, 0)["changed"])
        with self.assertRaises(QanunError):
            self.svc.auth_login("ali", "ali12345")
        self.svc.users_set_active(self.manager, uid, True)
        self.assertEqual(self.svc.auth_login("ali", "ali12345")["user_id"], uid)
        with self.assertRaises(QanunError):
            self.svc.users_set_active(self.manager, uid, "false")

    def test_manager_patient_and_non_manager_protected(self):
        uid = self.make_staff()
        patient = self.svc.auth_patient("1234567890")
        for target in (self.manager["user_id"], patient["user_id"], 99999):
            with self.assertRaises(QanunError):
                self.svc.users_delete(self.manager, target)
            with self.assertRaises(QanunError):
                self.svc.users_set_active(self.manager, target, False)
        staff_actor = self.svc.auth_login("ali", "ali12345")
        with self.assertRaises(PermissionDenied):
            self.svc.users_delete(staff_actor, uid)
        with self.assertRaises(PermissionDenied):
            self.svc.users_set_active(staff_actor, uid, False)

    def test_username_edit_and_uniqueness(self):
        uid = self.make_staff()
        other = self.make_staff("sara", "sara12345", "warehouseKeeper")
        self.svc.users_update(self.manager, uid, "علی", username="ali2")
        self.assertEqual(self.svc.auth_login("ali2", "ali12345")["user_id"], uid)
        with self.assertRaises(QanunError):
            self.svc.users_update(self.manager, other, "سارا", username="ali2")
        with self.assertRaises(QanunError):
            self.svc.users_update(self.manager, other, "سارا", username="boss")
        # Deactivated username stays reserved, with a helpful message.
        self.svc.users_set_active(self.manager, uid, False)
        with self.assertRaises(QanunError) as error:
            self.svc.users_create(
                self.manager, "ali2", "new12345", "جدید", "pharmacist")
        self.assertIn("غیرفعال", str(error.exception))

    def test_notice_to_inactive_recipient_rejected(self):
        uid = self.make_staff()
        self.svc.users_set_active(self.manager, uid, False)
        with self.assertRaises(QanunError):
            self.svc.notices_send(self.manager, [uid], "پیام")

    def _api_login(self, api, username, password):
        response = api.dispatch(
            None, "auth.login", {"username": username, "password": password})
        self.assertTrue(response["ok"], response)
        return response["data"]["token"]

    def test_session_invalidated_on_deactivate_delete_password_role(self):
        api = Api(self.db, self.svc)
        uid = self.make_staff()
        token = self._api_login(api, "ali", "ali12345")
        self.assertTrue(api.dispatch(token, "auth.me", {})["ok"])
        # Password change (string user_id, as raw RPC may send) kills session.
        self.svc.users_update(
            self.manager, str(uid), "کارمند", password="new12345")
        self.assertFalse(api.dispatch(token, "auth.me", {})["ok"])
        token = self._api_login(api, "ali", "new12345")
        # Role change kills session.
        self.svc.users_update(self.manager, uid, "کارمند", role="warehouseKeeper")
        self.assertFalse(api.dispatch(token, "auth.me", {})["ok"])
        token = self._api_login(api, "ali", "new12345")
        # Deactivation kills session.
        self.svc.users_set_active(self.manager, uid, False)
        self.assertFalse(api.dispatch(token, "auth.me", {})["ok"])

    def test_manager_token_denied_from_lan_for_user_delete(self):
        api = Api(self.db, self.svc)
        uid = self.make_staff()
        response = api.dispatch(
            None, "auth.admin_login",
            {"username": "boss", "password": "boss123"}, local_only=True)
        token = response["data"]["token"]
        denied = api.dispatch(
            token, "users.delete", {"user_id": uid}, local_only=False)
        self.assertFalse(denied["ok"])
        allowed = api.dispatch(
            token, "users.delete", {"user_id": uid}, local_only=True)
        self.assertTrue(allowed["ok"], allowed)

    def _old_schema_db(self, path):
        """Create a pre-is_active database from the current schema text."""
        schema = (pathlib.Path(__file__).parents[1] / "schema.sql").read_text(
            encoding="utf-8")
        # Only the users-table columns (trailing comma); drugs.is_active stays.
        schema = re.sub(r"\n\s*is_active\s+INTEGER[^\n]*,", "", schema, count=1)
        schema = re.sub(r"\n\s*auth_version\s+INTEGER[^\n]*,", "", schema, count=1)
        conn = sqlite3.connect(path)
        conn.executescript(schema)
        conn.execute(
            """INSERT INTO users(role,full_name,username,password_hash)
               VALUES ('manager','مدیر','boss','x')""")
        conn.execute(
            """INSERT INTO users(role,full_name,username,password_hash)
               VALUES ('pharmacist','کارمند','ali','x')""")
        conn.commit()
        conn.close()

    def test_migration_from_old_database(self):
        old_path = pathlib.Path(self.tmp.name) / "old.db"
        self._old_schema_db(old_path)
        db = Database(old_path)
        try:
            with db.read() as conn:
                rows = conn.execute(
                    "SELECT username, is_active, auth_version FROM users "
                    "ORDER BY user_id").fetchall()
                self.assertEqual(
                    [(r["username"], r["is_active"], r["auth_version"]) for r in rows],
                    [("boss", 1, 0), ("ali", 1, 0)])
                self.assertEqual(
                    conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            revision = db.revision()
            db.ensure_user_account_columns()  # idempotent
            self.assertEqual(db.revision(), revision)
        finally:
            db.close()

    def test_restore_old_backup_and_manager_normalization(self):
        old_path = pathlib.Path(self.tmp.name) / "backup.db"
        self._old_schema_db(old_path)
        self.db.restore_bytes(old_path.read_bytes())
        with self.db.read() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM users WHERE is_active=1").fetchone()[0], 2)
        # A crafted backup with an inactive/malformed manager must not lock
        # the sole manager out: normalization forces manager/patient active
        # and fails malformed staff values closed.
        with self.db.transaction() as conn:
            conn.execute("UPDATE users SET is_active=0 WHERE role='manager'")
            conn.execute("PRAGMA ignore_check_constraints=ON")
            conn.execute("UPDATE users SET is_active=2 WHERE username='ali'")
            conn.execute("PRAGMA ignore_check_constraints=OFF")
        self.db.ensure_user_account_columns()
        with self.db.read() as conn:
            states = dict(conn.execute(
                "SELECT username, is_active FROM users").fetchall())
        self.assertEqual(states, {"boss": 1, "ali": 0})


if __name__ == "__main__":
    unittest.main()
