"""Authentication, patient identification, and staff account administration."""

from __future__ import annotations

from database import hash_password, seed_demo_notice_if_needed, verify_password

from .base import ServiceBase
from .common import (
    PermissionDenied, QanunError, STAFF_ROLES, audit, public_user, text, whole,
)


class AuthMixin(ServiceBase):
    """Local admin authentication, LAN staff/patient login, and staff CRUD."""

    def _authenticate_password(self, username, password, roles):
        """Return a user row matching one of ``roles`` and the password."""
        username = text(username, "نام کاربری")
        if not isinstance(password, str):
            raise QanunError("رمز عبور را وارد کنید.")
        placeholders = ",".join("?" for _ in roles)
        with self.db.read() as conn:
            row = conn.execute(
                f"""SELECT * FROM users
                    WHERE username=? AND role IN ({placeholders})""",
                (username, *roles)).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            raise QanunError("نام کاربری یا رمز عبور نادرست است.")
        return row

    def auth_login(self, username, password):
        """Authenticate a staff account; manager accounts are local-only.

        Staff and patient clients use the LAN transport, so manager credentials
        must never be accepted here. The dedicated admin tab calls
        ``auth_admin_login`` against the loopback host instead.
        """
        username = text(username, "نام کاربری")
        if not isinstance(password, str):
            raise QanunError("رمز عبور را وارد کنید.")
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username=? AND role<>'patient'", (username,)).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            raise QanunError("نام کاربری یا رمز عبور نادرست است.")
        if row["role"] == "manager":
            raise PermissionDenied(
                "ورود مدیر فقط از زبانهٔ «مدیر» روی دستگاه مدیر امکان‌پذیر است.")
        actor = {"user_id": row["user_id"], "role": row["role"]}
        with self.db.transaction() as conn:
            audit(conn, actor, "login", "ورود به سامانه")
        return public_user(row)

    def auth_admin_status(self):
        """Report only whether a local administrator exists.

        This is a read-only operation and is called during startup before the
        admin tab is opened. It never creates a database or a user.
        """
        return {"configured": self.db.has_manager()}

    def auth_admin_setup(self, username, password, full_name):
        """Create the sole manager in one race-safe transaction."""
        username = text(username, "نام کاربری")
        full_name = text(full_name, "نام و نام خانوادگی")
        try:
            digest = hash_password(password)
        except ValueError as error:
            raise QanunError(str(error)) from None
        with self.db.transaction() as conn:
            if conn.execute(
                    "SELECT 1 FROM users WHERE role='manager' LIMIT 1").fetchone():
                raise QanunError("حساب مدیر از قبل روی این سیستم ساخته شده است.")
            if conn.execute(
                    "SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                raise QanunError("این نام کاربری قبلاً ثبت شده است.")
            cursor = conn.execute(
                """INSERT INTO users(role,full_name,username,password_hash)
                   VALUES ('manager',?,?,?)""",
                (full_name, username, digest))
            manager_id = cursor.lastrowid
            actor = {"user_id": manager_id, "role": "manager"}
            audit(conn, actor, "admin_setup", "ساخت حساب مدیر محلی")
            # Demo databases can be seeded before the first manager exists.
            # Add the sample notice now, inside the same transaction.
            seed_demo_notice_if_needed(conn, manager_id)
            row = conn.execute(
                "SELECT * FROM users WHERE user_id=?", (manager_id,)).fetchone()
        return public_user(row)

    def auth_admin_login(self, username, password):
        """Authenticate the sole manager against the local database."""
        row = self._authenticate_password(username, password, ("manager",))
        actor = {"user_id": row["user_id"], "role": "manager"}
        with self.db.transaction() as conn:
            audit(conn, actor, "admin_login", "ورود مدیر به سامانه")
        return public_user(row)

    def auth_patient(self, national_id):
        """Identify or lazily create a patient account using a ten-digit national ID."""
        national_id = text(national_id, "کد ملی")
        if len(national_id) != 10 or not national_id.isdigit():
            raise QanunError("کد ملی باید ده رقم باشد.")
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE role='patient' AND national_id=?",
                (national_id,)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO users(role,national_id) VALUES ('patient',?)",
                    (national_id,))
                row = conn.execute(
                    "SELECT * FROM users WHERE role='patient' AND national_id=?",
                    (national_id,)).fetchone()
            audit(conn, public_user(row), "patient_login", "ورود بیمار با کد ملی")
        return public_user(row)

    def auth_logout(self, actor):
        """Write a logout audit event for any authenticated actor."""
        self._require(actor, allow_patient=True)
        with self.db.transaction() as conn:
            audit(conn, actor, "logout", "خروج از سامانه")

    def admin_notices_list(self, actor):
        """Return pending migration notices to the local manager."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("این اطلاعات فقط برای مدیر است.")
        return self.db.pending_admin_notices()

    def admin_notice_ack(self, actor, notice_id):
        """Acknowledge one migration notice shown to the local manager."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("این عملیات فقط برای مدیر است.")
        self.db.acknowledge_admin_notice(whole(notice_id, "شناسه اعلان", 1))
        return True

    def users_list(self, actor):
        """List staff accounts; manager-only and never includes the manager."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("فهرست حساب‌ها فقط برای مدیر است.")
        with self.db.read() as conn:
            return [dict(row) for row in conn.execute(
                """SELECT user_id, role, full_name, username FROM users
                   WHERE role IN ('pharmacist','warehouseKeeper')
                   ORDER BY role, username""")]

    def users_create(self, actor, username, password, full_name, role):
        """Create a staff account with a hashed password; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ایجاد حساب فقط برای مدیر است.")
        username = text(username, "نام کاربری")
        full_name = text(full_name, "نام و نام خانوادگی")
        if role == "manager":
            raise QanunError("ساخت مدیر از بخش کاربران مجاز نیست؛ مدیر فقط یک بار ساخته می‌شود.")
        if role not in STAFF_ROLES:
            raise QanunError("نقش کاربر معتبر نیست.")
        try:
            digest = hash_password(password)
        except ValueError as error:
            raise QanunError(str(error)) from None
        with self.db.transaction() as conn:
            if conn.execute(
                    "SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                raise QanunError("این نام کاربری قبلاً ثبت شده است.")
            cursor = conn.execute(
                """INSERT INTO users(role,full_name,username,password_hash)
                   VALUES (?,?,?,?)""",
                (role, full_name, username, digest))
            audit(conn, actor, "user_create",
                  f"ایجاد حساب {username} با نقش {role}")
            return cursor.lastrowid

    def users_update(self, actor, user_id, full_name, role=None, password=None):
        """Update a staff profile, role, or password; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ویرایش حساب فقط برای مدیر است.")
        user_id = whole(user_id, "شناسه کاربر", 1)
        full_name = text(full_name, "نام و نام خانوادگی")
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
            if row is None or row["role"] == "patient":
                raise QanunError("حساب کارمند پیدا نشد.")
            if row["role"] == "manager":
                raise QanunError("حساب مدیر فقط از بخش ورود مدیر قابل مدیریت است.")
            role = role or row["role"]
            if role == "manager":
                raise QanunError("تبدیل کاربر به مدیر مجاز نیست.")
            if role not in STAFF_ROLES:
                raise QanunError("نقش کاربر معتبر نیست.")
            conn.execute(
                "UPDATE users SET full_name=?, role=? WHERE user_id=?",
                (full_name, role, user_id))
            if password:
                try:
                    digest = hash_password(password)
                except ValueError as error:
                    raise QanunError(str(error)) from None
                conn.execute(
                    "UPDATE users SET password_hash=? WHERE user_id=?",
                    (digest, user_id))
            audit(conn, actor, "user_update", f"ویرایش حساب {row['username']}")
