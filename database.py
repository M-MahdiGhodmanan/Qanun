"""SQLite storage for the central Qanun service.

The desktop server owns one connection to a local SQLite database. All reads
and writes are serialized by a reentrant lock because HTTP worker threads share
that connection. Every state-changing service command runs in one transaction
together with its audit entries and a single increment of ``store_state``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path


SCHEMA = Path(__file__).with_name("schema.sql")
DEFAULT_DISPLAY_NAME = "قانون — داروخانه"
# PBKDF2-HMAC-SHA256 work factor used for all newly stored password hashes.
PASSWORD_ROUNDS = 600_000
# Tables that must exist before a backup is accepted for restore. This is a
# structural allow-list, not a full schema-version check.
REQUIRED_TABLES = {
    "users", "storage_profiles", "drugs", "drug_substitutions", "storage_locations",
    "location_profiles", "batches", "sales_invoices", "invoice_lines", "non_sale_exits",
    "customer_returns", "waste_records", "audit_events", "notifications",
    "notification_recipients", "notification_replies", "work_reports", "store_state",
}


def now_text():
    """Return pharmacy-local time in the timestamp format required by SQL."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def hash_password(password):
    """Hash a password with a fresh salt using PBKDF2-HMAC-SHA256.

    Stored format: ``pbkdf2_sha256$rounds$salt_hex$digest_hex``. The iteration
    count is embedded so existing hashes remain verifiable if the default
    work factor changes later.
    """
    if not isinstance(password, str) or len(password.strip()) < 6:
        raise ValueError("رمز عبور باید حداقل ۶ نویسه باشد.")
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ROUNDS)
    return f"pbkdf2_sha256${PASSWORD_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password, stored):
    """Verify a password against a stored hash using constant-time comparison."""
    try:
        scheme, rounds, salt, digest = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        expected = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds))
        return hmac.compare_digest(expected.hex(), digest)
    except (AttributeError, ValueError):
        return False


class Database:
    """Own the SQLite connection, locking, transactions, and snapshot backup.

    ``read`` and ``transaction`` are context managers that both acquire the
    same reentrant lock. ``transaction`` is also reentrant: nested calls join
    the outer transaction, and only the outermost commit advances the shared
    revision counter once.
    """

    def __init__(self, path, initialize=True):
        self.path = Path(path)
        if str(self.path).startswith(("\\\\", "//")):
            raise ValueError("پایگاه دادهٔ مدیر باید روی همین رایانه ذخیره شود، نه روی مسیر شبکه‌ای.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.depth = 0
        self.conn = self._connect()
        if initialize:
            self._initialize()
            self.ensure_profiles()
            self.ensure_server_meta()
            self.ensure_admin_constraint()
            self.ensure_user_account_columns()

    def _connect(self):
        """Open the shared connection with explicit transaction and FK control.

        ``isolation_level=None`` disables sqlite3's implicit transaction
        management so ``transaction`` can issue BEGIN IMMEDIATE and COMMIT
        explicitly. WAL keeps readers independent on disk, while the process
        lock serializes access to the single shared connection.
        """
        conn = sqlite3.connect(self.path, check_same_thread=False,
                               isolation_level=None, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA recursive_triggers = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def _initialize(self):
        """Create the schema when this is a brand-new database file."""
        if self.conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'").fetchone():
            return
        self.conn.executescript(SCHEMA.read_text(encoding="utf-8"))
        self.conn.execute("PRAGMA foreign_keys = ON")

    def ensure_profiles(self):
        """Insert the three default storage profiles once, on an empty table."""
        if self.conn.execute("SELECT COUNT(*) FROM storage_profiles").fetchone()[0]:
            return
        with self.transaction() as conn:
            for conditions in ("یخچال (۲ تا ۸ درجه)", "محل خنک (۸ تا ۱۵ درجه)",
                               "اتاق خشک (۱۵ تا ۲۵ درجه)"):
                conn.execute("INSERT INTO storage_profiles(conditions) VALUES (?)", (conditions,))

    def manager_count(self):
        """Return the number of manager accounts in this database."""
        with self.read() as conn:
            return int(conn.execute(
                "SELECT COUNT(*) FROM users WHERE role='manager'").fetchone()[0])

    def has_manager(self):
        """Return whether this database already contains an administrator."""
        with self.read() as conn:
            return conn.execute(
                "SELECT 1 FROM users WHERE role='manager' LIMIT 1").fetchone() is not None

    def ensure_admin_constraint(self):
        """Migrate legacy databases to the one-manager invariant.

        Older Qanun databases could contain more than one manager because the
        role was editable through staff user management. The migration keeps
        the oldest manager (lowest ``user_id``), demotes the rest to
        pharmacist with audit entries, and records a one-time admin notice.
        Adding the index itself is metadata-only and does not advance the
        shared business revision.
        """
        with self.lock:
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS admin_notices (
                    notice_id INTEGER PRIMARY KEY,
                    body TEXT NOT NULL CHECK (length(trim(body)) > 0),
                    created_at TEXT NOT NULL CHECK (datetime(created_at,'+0 seconds') IS created_at),
                    acknowledged_at TEXT CHECK (acknowledged_at IS NULL OR datetime(acknowledged_at,'+0 seconds') IS acknowledged_at)
                ) STRICT""")
            managers = self.conn.execute(
                """SELECT user_id, username FROM users
                   WHERE role='manager' ORDER BY user_id""").fetchall()
            if len(managers) > 1:
                keeper = managers[0]
                demoted = managers[1:]
                # Demotions are a real business-data correction, so keep the
                # role changes, audit rows and revision bump in one transaction.
                with self.transaction() as conn:
                    for row in demoted:
                        conn.execute(
                            "UPDATE users SET role='pharmacist' WHERE user_id=?",
                            (row["user_id"],))
                        conn.execute(
                            """INSERT INTO audit_events(actor_id,occurred_at,operation_type,
                               description) VALUES (?,?,?,?)""",
                            (keeper["user_id"], now_text(), "admin_migration",
                             f"تبدیل نقش مدیر اضافی {row['username']} به داروساز"))
                    conn.execute(
                        """CREATE UNIQUE INDEX IF NOT EXISTS one_manager_per_system
                           ON users(role) WHERE role='manager'""")
                    conn.execute(
                        "INSERT INTO admin_notices(body,created_at) VALUES (?,?)",
                        ("در پایگاه دادهٔ قبلی چند حساب مدیر وجود داشت؛ فقط قدیمی‌ترین "
                         "مدیر حفظ و بقیه به داروساز تغییر داده شدند.", now_text()))
                return {"kept": dict(keeper), "demoted": [dict(row) for row in demoted]}
            self.conn.execute(
                """CREATE UNIQUE INDEX IF NOT EXISTS one_manager_per_system
                   ON users(role) WHERE role='manager'""")
            return {"kept": dict(managers[0]) if managers else None, "demoted": []}


    def ensure_user_account_columns(self):
        """Migrate legacy databases to staff deactivation + auth versioning.

        ``is_active`` implements manager deactivation of staff accounts and
        ``auth_version`` invalidates sessions after credential/role changes.
        Manager and patient rows are always active by invariant (a restored
        or hand-edited backup must never lock out the sole manager), and any
        malformed staff value fails closed to inactive. Metadata-only: this
        does not advance the shared business revision.
        """
        with self.lock:
            columns = {row[1] for row in self.conn.execute("PRAGMA table_info(users)")}
            if "is_active" not in columns:
                self.conn.execute(
                    "ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL "
                    "DEFAULT 1 CHECK (is_active IN (0,1))")
            if "auth_version" not in columns:
                self.conn.execute(
                    "ALTER TABLE users ADD COLUMN auth_version INTEGER NOT NULL "
                    "DEFAULT 0 CHECK (auth_version >= 0)")
            self.conn.execute(
                "UPDATE users SET is_active=1 WHERE role IN ('manager','patient')")
            self.conn.execute(
                """UPDATE users SET is_active=CASE WHEN is_active=1 THEN 1 ELSE 0 END
                   WHERE role NOT IN ('manager','patient')""")
            self.conn.execute(
                """UPDATE users SET auth_version=0
                   WHERE typeof(auth_version) <> 'integer' OR auth_version < 0""")

    def pending_admin_notices(self):
        """Return unacknowledged migration notices for the local manager."""
        with self.read() as conn:
            return [dict(row) for row in conn.execute(
                """SELECT notice_id, body, created_at FROM admin_notices
                   WHERE acknowledged_at IS NULL ORDER BY notice_id""")]

    def acknowledge_admin_notice(self, notice_id):
        """Mark one migration notice as read without changing business data."""
        with self.lock:
            self.conn.execute(
                """UPDATE admin_notices SET acknowledged_at=?
                   WHERE notice_id=? AND acknowledged_at IS NULL""",
                (now_text(), int(notice_id)))

    def ensure_server_meta(self, display_name=None):
        """Create or migrate the single stable server identity row.

        Older databases and backups do not contain ``server_meta``. Migration
        creates the table and inserts one UUID once, without changing the
        business revision. An explicit display name updates the label while
        preserving the server identity.
        """
        cleaned = None
        if display_name is not None:
            if not isinstance(display_name, str) or not display_name.strip():
                raise ValueError("نام نمایشی سرور نمی‌تواند خالی باشد.")
            cleaned = display_name.strip()
        with self.lock:
            # Keep migration outside a business transaction: server identity is
            # infrastructure metadata and must not advance the shared revision.
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS server_meta (
                    server_id TEXT PRIMARY KEY CHECK (length(trim(server_id)) > 0),
                    display_name TEXT NOT NULL CHECK (length(trim(display_name)) > 0),
                    created_at TEXT NOT NULL CHECK (datetime(created_at,'+0 seconds') IS created_at)
                ) STRICT""")
            row = self.conn.execute(
                """SELECT server_id, display_name, created_at FROM server_meta
                   ORDER BY created_at, server_id LIMIT 1""").fetchone()
            if row is None:
                server_id = str(uuid.uuid4())
                self.conn.execute(
                    "INSERT INTO server_meta(server_id, display_name, created_at) VALUES (?,?,?)",
                    (server_id, cleaned or DEFAULT_DISPLAY_NAME, now_text()))
            elif cleaned is not None and cleaned != row["display_name"]:
                self.conn.execute(
                    "UPDATE server_meta SET display_name=? WHERE server_id=?",
                    (cleaned, row["server_id"]))
            row = self.conn.execute(
                """SELECT server_id, display_name, created_at FROM server_meta
                   ORDER BY created_at, server_id LIMIT 1""").fetchone()
            return dict(row)

    def server_meta(self):
        """Return the public server identity, migrating old databases if needed."""
        with self.lock:
            exists = self.conn.execute(
                """SELECT 1 FROM sqlite_master
                   WHERE type='table' AND name='server_meta'""").fetchone()
            row = None
            if exists is not None:
                row = self.conn.execute(
                    """SELECT server_id, display_name, created_at FROM server_meta
                       ORDER BY created_at, server_id LIMIT 1""").fetchone()
            if row is None:
                return self.ensure_server_meta()
            return dict(row)

    def server_id(self):
        """Return the stable UUID identifying this database/server."""
        return self.server_meta()["server_id"]

    def display_name(self):
        """Return the public display name shown to LAN clients."""
        return self.server_meta()["display_name"]

    def set_display_name(self, display_name):
        """Update the public display name without changing the server UUID."""
        return self.ensure_server_meta(display_name)

    @contextmanager
    def read(self):
        """Serialize read access and yield the shared connection.

        The lock prevents interleaving with a transaction on the same
        connection. Callers must not mutate state inside this context.
        """
        with self.lock:
            yield self.conn

    @contextmanager
    def transaction(self):
        """Run a unit of work with one lock, one commit, and one revision bump.

        The outermost call issues ``BEGIN IMMEDIATE`` so the write lock is
        acquired before any domain checks. Any exception rolls the whole unit
        back, including audit rows. Nested calls share the outer transaction
        and must not assume their changes are committed when they return.
        """

        with self.lock:
            if self.depth:
                self.depth += 1
                try:
                    yield self.conn
                finally:
                    self.depth -= 1
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self.depth = 1
            try:
                yield self.conn
                self.conn.execute("UPDATE store_state SET revision = revision + 1 WHERE state_id = 1")
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            finally:
                self.depth = 0

    def revision(self):
        """Return the current shared data revision used by clients for refresh."""
        with self.read() as conn:
            return conn.execute("SELECT revision FROM store_state WHERE state_id=1").fetchone()[0]

    def backup_bytes(self):
        """Return a consistent, self-contained SQLite snapshot as bytes.

        WAL is checkpointed first, then SQLite's online backup API writes a
        temporary single-file copy. The temporary file is always removed.
        """
        with self.lock:
            self.conn.execute("PRAGMA wal_checkpoint(FULL)")
            temporary = self.path.with_suffix(".backup.tmp")
            temporary.unlink(missing_ok=True)
            target = sqlite3.connect(temporary)
            try:
                self.conn.backup(target)
            finally:
                target.close()
            try:
                return temporary.read_bytes()
            finally:
                temporary.unlink(missing_ok=True)

    def restore_bytes(self, data):
        """Validate and atomically replace the live database with a snapshot.

        Validation happens on a temporary file before the live connection is
        touched. While holding the lock, the current file is preserved as a
        ``.before-restore.sqlite3`` rollback copy until the replacement opens
        successfully. The restored database gets one revision bump so clients
        discard stale caches; the in-memory session table is cleared by the
        RPC layer after this call.
        """
        temporary = self.path.with_suffix(".restore.tmp")
        temporary.write_bytes(data)
        check = sqlite3.connect(temporary)
        try:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("فایل پشتیبان سالم نیست.")
            tables = {row[0] for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            if not REQUIRED_TABLES <= tables:
                raise ValueError("فایل پشتیبان متعلق به سامانهٔ قانون نیست.")
        finally:
            check.close()
        with self.lock:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.conn.close()
            previous = self.path.with_suffix(".before-restore.sqlite3")
            try:
                if self.path.exists():
                    os.replace(self.path, previous)
                for suffix in ("-wal", "-shm"):
                    Path(str(self.path) + suffix).unlink(missing_ok=True)
                os.replace(temporary, self.path)
                self.conn = self._connect()
                # Old snapshots may predate server_meta; recreate it after the
                # replacement so the restored database is immediately usable.
                self.ensure_server_meta()
                # Restored backups may also predate the one-manager invariant.
                # Normalize them before the live service can accept sessions.
                self.ensure_admin_constraint()
                self.ensure_user_account_columns()
                self.conn.execute("UPDATE store_state SET revision = revision + 1 WHERE state_id = 1")
            except BaseException:
                if previous.exists():
                    for suffix in ("-wal", "-shm"):
                        Path(str(self.path) + suffix).unlink(missing_ok=True)
                    self.path.unlink(missing_ok=True)
                    os.replace(previous, self.path)
                self.conn = self._connect()
                raise

    def close(self):
        """Close the shared connection while tolerating an already-closed DB."""
        with self.lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass


def today():
    """Return the local calendar date as ISO text (YYYY-MM-DD)."""
    return date.today().isoformat()


def days_until(value):
    """Return signed whole days from today to an ISO date (negative = expired)."""
    return (date.fromisoformat(value) - date.today()).days


def seed_demo(db):
    """Insert the demonstration catalogue, shelves, batches, and notice.

    The operation is idempotent at the dataset level: it does nothing once at
    least one drug exists. The caller (``Service.seed_demo``) then adds a sale
    and a waste request through normal business operations.
    """
    if db.conn.execute("SELECT COUNT(*) FROM drugs").fetchone()[0]:
        return False
    with db.transaction() as conn:
        profiles = {row["conditions"]: row["profile_id"] for row in conn.execute(
            "SELECT profile_id, conditions FROM storage_profiles")}
        dry = profiles["اتاق خشک (۱۵ تا ۲۵ درجه)"]
        cool = profiles["محل خنک (۸ تا ۱۵ درجه)"]
        fridge = profiles["یخچال (۲ تا ۸ درجه)"]

        def staff(username, password, role, full_name):
            conn.execute(
                "INSERT INTO users(role, full_name, username, password_hash) VALUES (?,?,?,?)",
                (role, full_name, username, hash_password(password)))
            return conn.execute("SELECT user_id FROM users WHERE username=?", (username,)).fetchone()[0]

        pharmacist = staff("pharmacist", "pharma123", "pharmacist", "داروساز شیفت")
        warehouse = staff("warehouse", "store123", "warehouseKeeper", "انباردار")
        shelves = {}
        for name, supported in (("قفسه A-1", (dry, cool)), ("قفسه B-1", (dry, cool, fridge)),
                                ("یخچال ۱", (fridge,))):
            cursor = conn.execute(
                "INSERT INTO storage_locations(name, kind, description) VALUES (?,'shelf','')", (name,))
            shelves[name] = cursor.lastrowid
            for profile in supported:
                conn.execute("INSERT INTO location_profiles(location_id, profile_id) VALUES (?,?)",
                             (cursor.lastrowid, profile))

        drugs = [
            ("DRG-001", "6260000000011", "استامینوفن ۵۰۰", "Paracetamol", "داروپخش", "۵۰۰ میلی‌گرم", "قرص", "OTC", dry, 45_000, 20, 10),
            ("DRG-002", "6260000000028", "ایبوپروفن ۴۰۰", "Ibuprofen", "عبیدی", "۴۰۰ میلی‌گرم", "قرص", "OTC", dry, 62_000, 15, None),
            ("DRG-003", "6260000000035", "آموکسی‌سیلین ۵۰۰", "Amoxicillin", "فارماشیمی", "۵۰۰ میلی‌گرم", "کپسول", "prescription", dry, 98_000, 10, 4),
            ("DRG-004", "6260000000042", "انسولین رپید", "Insulin aspart", "نوونوردیسک", "۱۰۰ واحد", "ویال", "prescription", fridge, 1_250_000, 5, 2),
            ("DRG-005", "6260000000059", "متفرمین ۵۰۰", "Metformin", "تهران‌شیمی", "۵۰۰ میلی‌گرم", "قرص", "prescription", dry, 38_000, 30, None),
        ]
        ids = {}
        for code, barcode, brand, generic, maker, dose, form, category, profile, price, minimum, cap in drugs:
            cursor = conn.execute(
                """INSERT INTO drugs(drug_code,barcode,brand_name,generic_name,manufacturer,dose,form,
                   category,storage_profile_id,official_price,min_stock,max_purchase_qty)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                (code, barcode, brand, generic, maker, dose, form, category, profile, price, minimum, cap))
            ids[code] = cursor.lastrowid

        received = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d %H:%M:%S")
        batches = [
            ("DRG-001", "LOT-A", 40, 28_000, "داروپخش", 8, "قفسه A-1"),
            ("DRG-001", "LOT-B", 30, 30_000, "داروپخش", 40, "قفسه A-1"),
            ("DRG-002", "LOT-C", 9, 42_000, "عبیدی", 50, "قفسه B-1"),
            ("DRG-003", "LOT-D", 18, 70_000, "فارماشیمی", 120, "قفسه A-1"),
            ("DRG-004", "LOT-E", 6, 900_000, "نوونوردیسک", 90, "یخچال ۱"),
            ("DRG-005", "LOT-F", 12, 25_000, "تهران‌شیمی", 200, "قفسه B-1"),
        ]
        for code, lot, qty, cost, supplier, days, shelf in batches:
            conn.execute(
                """INSERT INTO batches(drug_id,shelf_id,received_by,lot_number,received_at,expiry_date,
                   received_qty,purchase_price,supplier_name) VALUES (?,?,?,?,?,?,?,?,?)""",
                (ids[code], shelves[shelf], warehouse, lot, received,
                 (date.today() + timedelta(days=days)).isoformat(), qty, cost, supplier))

        # A demo manager is optional: on a fresh database the administrator is
        # created explicitly through the local admin tab later. Keep the demo
        # staff and catalogue ready, then add the sample notice once a manager
        # exists so the notice sender trigger remains valid.
        manager = conn.execute(
            "SELECT user_id FROM users WHERE role='manager' ORDER BY user_id LIMIT 1").fetchone()
        if manager is not None:
            seed_demo_notice_if_needed(conn, manager["user_id"])

    return True


def seed_demo_notice_if_needed(conn, manager_id):
    """Insert the sample demo notice once a manager is available.

    ``seed_demo`` can run before the first administrator is created. This
    helper is called again by ``auth_admin_setup`` and is intentionally
    idempotent so the notice is created exactly once.
    """
    if conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]:
        return False
    if not conn.execute("SELECT 1 FROM drugs LIMIT 1").fetchone():
        return False
    recipients = [row["user_id"] for row in conn.execute(
        """SELECT user_id FROM users
           WHERE username IN ('pharmacist','warehouse')
             AND role IN ('pharmacist','warehouseKeeper') AND is_active=1
           ORDER BY user_id""")]
    if not recipients:
        return False
    cursor = conn.execute(
        "INSERT INTO notifications(sender_id, body, sent_at) VALUES (?,?,?)",
        (manager_id, "شمارش موجودی قفسهٔ B-1 تا پایان هفته انجام شود.", now_text()))
    notice = cursor.lastrowid
    for user_id in recipients:
        conn.execute(
            "INSERT INTO notification_recipients(notice_id,user_id) VALUES (?,?)",
            (notice, user_id))
    return True
