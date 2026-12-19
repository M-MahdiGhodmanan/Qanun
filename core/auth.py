"""Authentication, patient identification, and staff account administration."""

from __future__ import annotations

from database import hash_password, verify_password

from .base import ServiceBase
from .common import PermissionDenied, QanunError, STAFF_ROLES, audit, public_user, text, whole


class AuthMixin(ServiceBase):
    """Login, patient identification, logout, and manager-only user administration."""

    def auth_login(self, username, password):
        """Authenticate a staff account and write a login audit event."""
        username = text(username, "نام کاربری")
        if not isinstance(password, str):
            raise QanunError("رمز عبور را وارد کنید.")
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username=? AND role<>'patient'", (username,)).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            raise QanunError("نام کاربری یا رمز عبور نادرست است.")
        actor = {"user_id": row["user_id"], "role": row["role"]}
        with self.db.transaction() as conn:
            audit(conn, actor, "login", "ورود به سامانه")
        return public_user(row)

    def auth_patient(self, national_id):
        """Identify or lazily create a patient account using a ten-digit national ID."""
        national_id = text(national_id, "کد ملی")
        if len(national_id) != 10 or not national_id.isdigit():
            raise QanunError("کد ملی باید ده رقم باشد.")
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE role='patient' AND national_id=?", (national_id,)).fetchone()
            if row is None:
                conn.execute("INSERT INTO users(role,national_id) VALUES ('patient',?)", (national_id,))
                row = conn.execute(
                    "SELECT * FROM users WHERE role='patient' AND national_id=?", (national_id,)).fetchone()
            audit(conn, public_user(row), "patient_login", "ورود بیمار با کد ملی")
        return public_user(row)

    def auth_logout(self, actor):
        """Write a logout audit event for any authenticated actor."""
        self._require(actor, allow_patient=True)
        with self.db.transaction() as conn:
            audit(conn, actor, "logout", "خروج از سامانه")

    def users_list(self, actor):
        """List staff accounts; manager-only by policy."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("فهرست حساب‌ها فقط برای مدیر است.")
        with self.db.read() as conn:
            return [dict(row) for row in conn.execute(
                """SELECT user_id, role, full_name, username FROM users
                   WHERE role<>'patient' ORDER BY role, username""")]

    def users_create(self, actor, username, password, full_name, role):
        """Create a staff account with a hashed password; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ایجاد حساب فقط برای مدیر است.")
        username = text(username, "نام کاربری")
        full_name = text(full_name, "نام و نام خانوادگی")
        if role not in STAFF_ROLES:
            raise QanunError("نقش کاربر معتبر نیست.")
        digest = hash_password(password)
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                raise QanunError("این نام کاربری قبلاً ثبت شده است.")
            cursor = conn.execute(
                "INSERT INTO users(role,full_name,username,password_hash) VALUES (?,?,?,?)",
                (role, full_name, username, digest))
            audit(conn, actor, "user_create", f"ایجاد حساب {username} با نقش {role}")
            return cursor.lastrowid

    def users_update(self, actor, user_id, full_name, role=None, password=None):
        """Update a staff profile, role, or password; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ویرایش حساب فقط برای مدیر است.")
        user_id = whole(user_id, "شناسه کاربر", 1)
        full_name = text(full_name, "نام و نام خانوادگی")
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            if row is None or row["role"] == "patient":
                raise QanunError("حساب کارمند پیدا نشد.")
            role = role or row["role"]
            if role not in STAFF_ROLES:
                raise QanunError("نقش کاربر معتبر نیست.")
            conn.execute("UPDATE users SET full_name=?, role=? WHERE user_id=?",
                         (full_name, role, user_id))
            if password:
                conn.execute("UPDATE users SET password_hash=? WHERE user_id=?",
                             (hash_password(password), user_id))
            audit(conn, actor, "user_update", f"ویرایش حساب {row['username']}")
