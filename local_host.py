"""Local administrator host controller for Qanun.

The administrator machine owns the SQLite database. This module keeps the
startup probe strictly read-only, owns the per-database process lock, starts
the HTTP server with a bounded readiness check, and returns a loopback client
for the admin tab. Staff and patient clients never use this module to open
SQLite directly.
"""

from __future__ import annotations

import errno
import os
import sqlite3
import threading
import time
from pathlib import Path

from client import Client
from discovery import DISCOVERY_PORT
from server import Server


_HELD_LOCKS = set()
_HELD_LOCKS_GUARD = threading.Lock()


class LocalHostError(RuntimeError):
    """Structured local-host startup error shown by the GUI."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)


def _is_loopback_host(host):
    value = str(host or "").strip().lower()
    return value in ("localhost", "::1") or value.startswith("127.")


def validate_local_database_path(path):
    """Reject UNC/network-share paths for the administrator database."""
    text = str(path)
    if text.startswith(("\\\\", "//")):
        raise LocalHostError(
            "invalid_database_path",
            "پایگاه دادهٔ مدیر باید روی همین رایانه ذخیره شود، نه روی مسیر شبکه‌ای.",
        )
    return Path(path)


def probe_admin_state(db_path):
    """Read-only check for an existing local database and manager row.

    The function deliberately does not create the file, its parent directory,
    or a SQLite connection in write mode. A missing database means the admin
    tab should offer account creation, not that the application should create
    a database during startup.
    """
    path = Path(db_path)
    state = {
        "configured": False,
        "exists": False,
        "error": None,
        "error_code": None,
        "path": str(path),
    }
    # Reject network-share paths before touching the filesystem so probing a
    # UNC path never hangs on an unreachable share.
    if str(path).startswith(("\\\\", "//")):
        state.update(
            configured=False,
            error="پایگاه دادهٔ مدیر نباید روی مسیر شبکه‌ای باشد.",
            error_code="invalid_database_path",
        )
        return state
    state["exists"] = path.exists()
    if not state["exists"]:
        return state
    if path.is_dir():
        state.update(
            configured=False,
            error="مسیر پایگاه داده یک پوشه است، نه فایل پایگاه داده.",
            error_code="database_error",
        )
        return state
    try:
        uri = f"{path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            users_table = conn.execute(
                """SELECT 1 FROM sqlite_master
                   WHERE type='table' AND name='users'""").fetchone()
            if users_table is None:
                state.update(
                    configured=False,
                    error="فایل موجود ساختار پایگاه دادهٔ قانون را ندارد.",
                    error_code="database_error",
                )
                return state
            state["configured"] = conn.execute(
                "SELECT 1 FROM users WHERE role='manager' LIMIT 1").fetchone() is not None
        finally:
            conn.close()
    except (sqlite3.Error, OSError, ValueError) as error:
        state.update(
            configured=False,
            error=f"خواندن پایگاه داده ممکن نشد: {error}",
            error_code="database_error",
        )
    return state


class _DatabaseLock:
    """Cross-platform non-blocking lock for one SQLite database path."""

    def __init__(self, db_path):
        self.path = Path(str(db_path) + ".lock")
        self.handle = None
        self.key = None

    def acquire(self):
        key = str(self.path.resolve()).lower() if os.name == "nt" else str(self.path.resolve())
        with _HELD_LOCKS_GUARD:
            if key in _HELD_LOCKS:
                raise LocalHostError(
                    "database_locked",
                    "یک نمونهٔ دیگر از سرور روی همین پایگاه داده در حال اجراست.",
                )
            self.path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(self.path, "a+b")
            try:
                if os.name == "nt":
                    import msvcrt
                    handle.seek(0)
                    if not handle.read(1):
                        handle.write(b"\0")
                        handle.flush()
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                handle.close()
                raise LocalHostError(
                    "database_locked",
                    "پایگاه داده توسط برنامهٔ دیگری در حال استفاده است.",
                ) from error
            self.handle = handle
            self.key = key
            _HELD_LOCKS.add(key)

    def release(self):
        if self.handle is None:
            return
        handle, key = self.handle, self.key
        self.handle = None
        self.key = None
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
            with _HELD_LOCKS_GUARD:
                _HELD_LOCKS.discard(key)


def _map_start_error(error, port=None):
    """Translate low-level startup failures into distinct Persian errors."""
    if isinstance(error, LocalHostError):
        return error
    if isinstance(error, PermissionError):
        return LocalHostError(
            "permission_denied",
            "دسترسی به فایل پایگاه داده یا درگاه سرور ممکن نشد.",
        )
    if isinstance(error, OSError):
        code = getattr(error, "errno", None)
        winerror = getattr(error, "winerror", None)
        if code in (errno.EADDRINUSE, 10048) or winerror == 10048:
            detail = f"درگاه {port} " if port else "درگاه سرور "
            return LocalHostError("port_in_use", detail + "در حال استفاده است.")
        if code in (errno.EACCES, errno.EPERM, 10013) or winerror in (5, 10013):
            return LocalHostError(
                "permission_denied",
                "دسترسی به فایل پایگاه داده یا درگاه سرور ممکن نشد.",
            )
    if isinstance(error, sqlite3.OperationalError):
        message = str(error).lower()
        if "locked" in message or "busy" in message:
            return LocalHostError(
                "database_locked",
                "پایگاه داده توسط برنامهٔ دیگری در حال استفاده است.",
            )
        if "unable to open" in message or "readonly" in message or "disk i/o" in message:
            return LocalHostError(
                "database_error",
                "باز کردن یا نوشتن پایگاه داده ممکن نشد.",
            )
    if isinstance(error, sqlite3.DatabaseError):
        return LocalHostError(
            "database_error",
            f"خواندن پایگاه داده ممکن نشد: {error}",
        )
    if isinstance(error, RuntimeError):
        return LocalHostError(
            "not_ready",
            "سرور محلی در زمان مقرر آماده نشد.",
        )
    if isinstance(error, ValueError):
        return LocalHostError("invalid_config", str(error))
    return LocalHostError("start_failed", f"راه‌اندازی سرور محلی ممکن نشد: {error}")


class LocalHost:
    """Own the local server lifecycle used by the administrator tab."""

    def __init__(self, db_path, host="0.0.0.0", port=8765, demo=False,
                 discovery_port=DISCOVERY_PORT, display_name=None,
                 enable_discovery=True, enable_firewall=True,
                 firewall_handler=None, discovery_host="0.0.0.0"):
        self.db_path = validate_local_database_path(db_path)
        self.host = host
        self.port = int(port)
        self.demo = bool(demo)
        self.discovery_port = int(discovery_port)
        self.display_name = display_name
        self.enable_discovery = bool(enable_discovery)
        self.enable_firewall = bool(enable_firewall)
        self.firewall_handler = firewall_handler
        self.discovery_host = discovery_host
        self.server = None
        self.firewall_warning = ""
        self.firewall_outcome = None
        self.bound_host = None
        self._lock = _DatabaseLock(self.db_path)

    @property
    def is_running(self):
        return self.server is not None

    @property
    def local_url(self):
        if self.server is None:
            raise LocalHostError("not_running", "سرور محلی هنوز اجرا نشده است.")
        return f"http://127.0.0.1:{self.server.port}"

    def probe_state(self):
        """Return the read-only admin state, using the live DB when available."""
        if self.server is not None:
            try:
                return {
                    "configured": self.server.db.has_manager(),
                    "exists": True,
                    "error": None,
                    "error_code": None,
                    "path": str(self.db_path),
                }
            except sqlite3.Error as error:
                return {
                    "configured": False,
                    "exists": True,
                    "error": f"خواندن پایگاه داده ممکن نشد: {error}",
                    "error_code": "database_error",
                    "path": str(self.db_path),
                }
        return probe_admin_state(self.db_path)

    def client(self):
        """Return a fresh loopback client for the actual bound server port."""
        if self.server is None:
            raise LocalHostError("not_running", "سرور محلی هنوز اجرا نشده است.")
        return Client(self.local_url)

    def start(self):
        """Start the local HTTP server, applying firewall fallback if needed."""
        if self.server is not None:
            return self
        self._lock.acquire()
        server = None
        try:
            server = Server(
                self.db_path,
                host=self.host,
                port=self.port,
                demo=self.demo,
                discovery_port=self.discovery_port,
                display_name=self.display_name,
                enable_discovery=self.enable_discovery and not _is_loopback_host(self.host),
                discovery_host=self.discovery_host,
            )
            server.start()
            self.bound_host = self.host
            if (self.enable_firewall and self.firewall_handler is not None
                    and not _is_loopback_host(self.host)):
                outcome = self.firewall_handler(
                    server.port, server.discovery_port or self.discovery_port)
                self.firewall_outcome = outcome
                if outcome.get("local_only"):
                    self.firewall_warning = outcome.get("message", "")
                    bound_port = server.port
                    server.stop()
                    server = Server(
                        self.db_path,
                        host="127.0.0.1",
                        port=bound_port,
                        demo=self.demo,
                        discovery_port=self.discovery_port,
                        display_name=self.display_name,
                        enable_discovery=False,
                    )
                    server.start()
                    self.bound_host = "127.0.0.1"
            self.server = server
            return self
        except Exception as error:
            if server is not None:
                try:
                    server.stop()
                except Exception:
                    pass
            self.server = None
            self._lock.release()
            raise _map_start_error(error, self.port) from error

    def start_server(self):
        """Backward-friendly alias for ``start``."""
        return self.start()

    def wait_ready(self, timeout=5.0):
        """Wait for the live server health endpoint, if one is running."""
        if self.server is None:
            return False
        return self.server.wait_ready(timeout=timeout)

    def stop(self):
        """Stop the server and release the per-database lock."""
        server, self.server = self.server, None
        if server is not None:
            try:
                server.stop()
            finally:
                pass
        self._lock.release()
        self.bound_host = None


__all__ = [
    "LocalHost", "LocalHostError", "probe_admin_state",
    "validate_local_database_path",
]
