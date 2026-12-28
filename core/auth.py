"""Authentication, patient identification, and staff account administration."""

from __future__ import annotations

import sqlite3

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
        # Checked after password verification, with the same generic message,
        # so inactivity is not an account-state oracle. Manager/patient rows
        # are always active by invariant.
        if row["role"] not in ("manager", "patient") and row["is_active"] != 1:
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
        if row["is_active"] != 1:
            raise QanunError("نام کاربری یا رمز عبور نادرست است.")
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

    # Every table/column that can reference a staff user. Used only to tell
    # the manager deterministically whether hard deletion is possible
    # (``has_history``); the delete itself is attempted under a savepoint so
    # a future FK table can never break the deactivation fallback.
    _USER_REF_COLUMNS = (
        ("batches", "received_by"), ("sales_invoices", "issued_by"),
        ("sales_invoices", "patient_id"), ("non_sale_exits", "recorded_by"),
        ("customer_returns", "recorded_by"), ("waste_records", "submitted_by"),
        ("waste_records", "finalized_by"), ("audit_events", "actor_id"),
        ("notifications", "sender_id"), ("notification_recipients", "user_id"),
    )

    def _require_manager(self, actor, message):
        """Manager-only gate, checked before any target lookup (no oracle)."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied(message)

    def _staff_target(self, conn, user_id):
        """Return a staff row, rejecting manager/patient/missing targets."""
        row = conn.execute(
            "SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()
        if row is None or row["role"] == "patient":
            raise QanunError("حساب کارمند پیدا نشد.")
        if row["role"] == "manager":
            raise QanunError("حساب مدیر فقط از بخش ورود مدیر قابل مدیریت است.")
        return row

    def _has_history(self, conn, user_id):
        """Whether any historical row references this user."""
        for table, column in self._USER_REF_COLUMNS:
            if conn.execute(
                    f"SELECT 1 FROM {table} WHERE {column}=? LIMIT 1",
                    (user_id,)).fetchone():
                return True
        return False

    @staticmethod
    def _identity(row):
        """Snapshot identity for audit descriptions (survives deletion)."""
        return (f"کاربر {row['username']} (شناسه {row['user_id']}، "
                f"{row['full_name']}، نقش {row['role']})")

    def users_list(self, actor):
        """List staff accounts; manager-only and never includes the manager.

        Each row carries ``is_active`` and ``has_history`` so the UI can say
        deterministically whether حذف means permanent deletion or
        deactivation before the manager clicks.
        """
        self._require_manager(actor, "فهرست حساب‌ها فقط برای مدیر است.")
        with self.db.read() as conn:
            rows = [dict(row) for row in conn.execute(
                """SELECT user_id, role, full_name, username, is_active FROM users
                   WHERE role IN ('pharmacist','warehouseKeeper')
                   ORDER BY is_active DESC, role, username""")]
            for row in rows:
                row["has_history"] = self._has_history(conn, row["user_id"])
            return rows

    def users_create(self, actor, username, password, full_name, role):
        """Create a staff account with a hashed password; manager-only."""
        self._require_manager(actor, "ایجاد حساب فقط برای مدیر است.")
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
            existing = conn.execute(
                "SELECT is_active FROM users WHERE username=?", (username,)).fetchone()
            if existing:
                if existing["is_active"] != 1:
                    raise QanunError(
                        "حساب غیرفعالی با این نام کاربری وجود دارد؛ آن را فعال کنید.")
                raise QanunError("این نام کاربری قبلاً ثبت شده است.")
            cursor = conn.execute(
                """INSERT INTO users(role,full_name,username,password_hash)
                   VALUES (?,?,?,?)""",
                (role, full_name, username, digest))
            audit(conn, actor, "user_create",
                  f"ایجاد حساب {username} با نقش {role}")
            return cursor.lastrowid

    def users_update(self, actor, user_id, full_name, role=None, password=None,
                     username=None):
        """Update a staff profile, username, role, or password; manager-only.

        ``username=None`` keeps the current username (old-client compatible).
        Role, username, or password changes bump ``auth_version`` so existing
        sessions are invalidated on their next request; a name-only edit does
        not log the user out. Editing a deactivated account is allowed (e.g.
        resetting its password before reactivation).
        """
        self._require_manager(actor, "ویرایش حساب فقط برای مدیر است.")
        user_id = whole(user_id, "شناسه کاربر", 1)
        full_name = text(full_name, "نام و نام خانوادگی")
        if username is not None:
            username = text(username, "نام کاربری")
        with self.db.transaction() as conn:
            row = self._staff_target(conn, user_id)
            role = role or row["role"]
            if role == "manager":
                raise QanunError("تبدیل کاربر به مدیر مجاز نیست.")
            if role not in STAFF_ROLES:
                raise QanunError("نقش کاربر معتبر نیست.")
            username = username or row["username"]
            if username != row["username"]:
                existing = conn.execute(
                    "SELECT is_active FROM users WHERE username=?",
                    (username,)).fetchone()
                if existing:
                    if existing["is_active"] != 1:
                        raise QanunError(
                            "حساب غیرفعالی با این نام کاربری وجود دارد؛ "
                            "آن را فعال کنید.")
                    raise QanunError("این نام کاربری قبلاً ثبت شده است.")
            digest = None
            if password:
                try:
                    digest = hash_password(password)
                except ValueError as error:
                    raise QanunError(str(error)) from None
            security_change = (role != row["role"] or username != row["username"]
                               or digest is not None)
            conn.execute(
                """UPDATE users SET full_name=?, role=?, username=?,
                   password_hash=COALESCE(?, password_hash),
                   auth_version=auth_version+? WHERE user_id=?""",
                (full_name, role, username, digest,
                 1 if security_change else 0, user_id))
            changes = [f"نام: {row['full_name']} ← {full_name}"]
            if username != row["username"]:
                changes.append(f"نام کاربری: {row['username']} ← {username}")
            if role != row["role"]:
                changes.append(f"نقش: {row['role']} ← {role}")
            if digest is not None:
                changes.append("رمز عبور تغییر کرد")
            audit(conn, actor, "user_update",
                  f"ویرایش {self._identity(row)}؛ " + "؛ ".join(changes))

    def users_set_active(self, actor, user_id, is_active):
        """Deactivate or reactivate a staff account; manager-only.

        Deactivation closes live sessions immediately (auth_version bump plus
        per-request revalidation) and blocks login; history is preserved and
        the username stays reserved. Reactivation makes the previous
        password valid again. Same-state calls are no-ops without audit noise.
        """
        self._require_manager(actor, "تغییر وضعیت حساب فقط برای مدیر است.")
        user_id = whole(user_id, "شناسه کاربر", 1)
        if type(is_active) is bool:
            is_active = int(is_active)
        if type(is_active) is not int or is_active not in (0, 1):
            raise QanunError("وضعیت فعال‌بودن معتبر نیست.")
        with self.db.read() as conn:
            row = self._staff_target(conn, user_id)
            if row["is_active"] == is_active:
                return {"user_id": user_id, "username": row["username"],
                        "is_active": is_active, "changed": False}
        with self.db.transaction() as conn:
            row = self._staff_target(conn, user_id)
            if row["is_active"] == is_active:
                return {"user_id": user_id, "username": row["username"],
                        "is_active": is_active, "changed": False}
            conn.execute(
                """UPDATE users SET is_active=?, auth_version=auth_version+1
                   WHERE user_id=?""", (is_active, user_id))
            audit(conn, actor,
                  "user_reactivate" if is_active else "user_deactivate",
                  ("فعال‌سازی " if is_active else "غیرفعال‌سازی ")
                  + self._identity(row))
            return {"user_id": user_id, "username": row["username"],
                    "is_active": is_active, "changed": True}

    def users_delete(self, actor, user_id):
        """Delete a staff account, or deactivate it if history references it.

        Hard deletion is only possible for a never-used account: any login,
        sale, receipt, notice, or audit row referencing the user makes the
        account part of immutable history, so it is deactivated instead
        (sessions closed, login blocked, username reserved, history kept).
        The DELETE is attempted under a savepoint so the FK constraints
        themselves are the authority, whatever tables reference users.
        """
        self._require_manager(actor, "حذف حساب فقط برای مدیر است.")
        user_id = whole(user_id, "شناسه کاربر", 1)
        with self.db.read() as conn:
            row = self._staff_target(conn, user_id)
            if row["is_active"] != 1 and self._has_history(conn, user_id):
                return {"outcome": "already_inactive", "username": row["username"]}
        with self.db.transaction() as conn:
            row = self._staff_target(conn, user_id)
            identity = self._identity(row)
            conn.execute("SAVEPOINT user_delete")
            try:
                conn.execute("DELETE FROM users WHERE user_id=?", (user_id,))
            except sqlite3.IntegrityError:
                conn.execute("ROLLBACK TO user_delete")
                conn.execute("RELEASE user_delete")
                if row["is_active"] == 1:
                    conn.execute(
                        """UPDATE users SET is_active=0,
                           auth_version=auth_version+1 WHERE user_id=?""",
                        (user_id,))
                    audit(conn, actor, "user_deactivate",
                          f"غیرفعال‌سازی {identity} (به دلیل سابقه، حذف قطعی ممکن نیست)")
                    return {"outcome": "deactivated", "username": row["username"]}
                return {"outcome": "already_inactive", "username": row["username"]}
            conn.execute("RELEASE user_delete")
            audit(conn, actor, "user_delete", f"حذف قطعی {identity}")
            return {"outcome": "deleted", "username": row["username"]}
