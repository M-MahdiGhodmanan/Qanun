"""Central JSON service that owns the Qanun SQLite database.

The manager machine runs this threaded HTTP server. Desktop clients connect
over the local network and call dotted RPC commands such as ``sales.commit``.
Sessions live only in memory and expire after ``SESSION_SECONDS``; the server
is intended for a trusted pharmacy LAN and does not provide TLS.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import secrets
import sqlite3
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from database import Database
from discovery import (
    APP_VERSION, DISCOVERY_PORT, PROTOCOL_VERSION, DiscoveryResponder,
)
from http_transport import open_direct
from service import PermissionDenied, QanunError, Service


# Absolute session lifetime from login (12 hours). Tokens are random URL-safe
# strings and are invalidated on logout or after a database restore.
SESSION_SECONDS = 12 * 60 * 60


def is_loopback_address(host):
    """Return whether an HTTP peer address is a loopback address."""
    value = str(host or "").strip().lower()
    if value == "localhost":
        return True
    if value.startswith("::ffff:"):
        value = value[7:]
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


class Api:
    """Transport-independent RPC dispatcher plus in-memory session store.

    Keeping dispatch separate from the HTTP handler makes authentication and
    error classification directly testable without opening a socket.
    """

    def __init__(self, db, service):
        self.db = db
        self.service = service
        self.sessions = {}
        self.lock = threading.Lock()

    def _ok(self, data):
        """Wrap a successful response with the current shared revision."""
        return {"ok": True, "data": data, "revision": self.db.revision()}

    def _error(self, code, message):
        """Return the stable JSON error envelope consumed by ``Client``."""
        return {"ok": False, "error": {"code": code, "message": message}}

    def health(self):
        """Return public server metadata without filesystem or secret details."""
        meta = self.db.server_meta()
        return {
            "ok": True,
            "revision": self.db.revision(),
            "server_id": meta["server_id"],
            "display_name": meta["display_name"],
            "protocol": PROTOCOL_VERSION,
            "app_version": APP_VERSION,
            "db_label": self.db.path.name,
        }

    def _token(self, user, local_only=False):
        """Issue an unguessable session token bound to a public user record."""
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions[token] = {
                "user": user,
                "expires": time.time() + SESSION_SECONDS,
                "local_only": bool(local_only),
            }
        return token

    def _actor(self, token, context=None):
        """Resolve a live token to an actor, rejecting stale sessions.

        The session snapshot is revalidated against the database on every
        request: deleted or deactivated staff, and any session issued before
        a credential/role/username change (``auth_version`` bump), are
        rejected immediately instead of at the 12-hour expiry. The returned
        actor always carries current identity fields. Manager and patient
        rows are always active by invariant.
        """
        if not isinstance(token, str) or not token:
            raise PermissionDenied("ابتدا وارد سامانه شوید.")
        local_only = True if context is None else bool(context.get("local_only", False))
        with self.lock:
            entry = self.sessions.get(token)
            if entry is None or entry["expires"] < time.time():
                self.sessions.pop(token, None)
                raise PermissionDenied("نشست شما منقضی شده است. دوباره وارد شوید.")
            snapshot = dict(entry["user"])
            entry_local_only = bool(entry.get("local_only"))
        # DB read outside Api.lock so session operations never stall behind a
        # long database transaction.
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE user_id=?",
                (snapshot["user_id"],)).fetchone()
        stale = (
            row is None
            or (row["role"] not in ("manager", "patient")
                and row["is_active"] != 1)
            or snapshot.get("auth_version", 0) != row["auth_version"])
        if stale:
            with self.lock:
                # Evict only if this is still the same session entry, so a
                # concurrent logout/re-login is never resurrected or clobbered.
                if self.sessions.get(token) is entry:
                    self.sessions.pop(token, None)
            raise PermissionDenied("نشست شما منقضی شده است. دوباره وارد شوید.")
        user = {"user_id": row["user_id"], "role": row["role"],
                "full_name": row["full_name"], "username": row["username"],
                "national_id": row["national_id"], "is_active": row["is_active"],
                "auth_version": row["auth_version"]}
        if (entry_local_only or user["role"] == "manager") and not local_only:
            raise PermissionDenied("نشست مدیر فقط روی دستگاه مدیر معتبر است.")
        with self.lock:
            if self.sessions.get(token) is entry:
                entry["user"] = user
        return dict(user)

    def dispatch(self, token, cmd, payload, context=None, local_only=None):
        """Authenticate and execute one RPC command.

        Public commands are ``auth.login``, ``auth.patient``, and the
        loopback-only ``auth.admin_*`` commands.
        Every other command requires a valid token. Dotted command names map
        to ``Service`` snake_case methods; private helpers and ``seed_demo``
        are not remotely callable. ``backup.import`` clears all sessions after
        restoring a snapshot because user identities may no longer match.
        """
        try:
            if not isinstance(cmd, str) or not isinstance(payload, dict):
                raise QanunError("درخواست معتبر نیست.")
            if local_only is None:
                # Direct unit calls default to local; the HTTP handler always
                # supplies a context derived from the real socket peer address.
                request_context = {"local_only": True if context is None
                                   else bool(context.get("local_only", False))}
            else:
                request_context = {"local_only": bool(local_only)}
            is_local = request_context["local_only"]

            admin_commands = {
                "auth_admin_status": "status",
                "auth.admin_status": "status",
                "auth_admin_setup": "setup",
                "auth.admin_setup": "setup",
                "auth_admin_login": "login",
                "auth.admin_login": "login",
            }
            if cmd in admin_commands:
                if not is_local:
                    raise PermissionDenied(
                        "ورود و مدیریت مدیر فقط روی خود دستگاه مدیر امکان‌پذیر است.")
                action = admin_commands[cmd]
                if action == "status":
                    return self._ok(self.service.auth_admin_status())
                if action == "setup":
                    user = self.service.auth_admin_setup(
                        payload.get("username"), payload.get("password"),
                        payload.get("full_name"))
                else:
                    user = self.service.auth_admin_login(
                        payload.get("username"), payload.get("password"))
                return self._ok({
                    "user": user,
                    "token": self._token(user, local_only=True),
                })

            if cmd == "auth.login":
                user = self.service.auth_login(payload.get("username"), payload.get("password"))
                return self._ok({"user": user, "token": self._token(user, local_only=False)})
            if cmd == "auth.patient":
                user = self.service.auth_patient(payload.get("national_id"))
                return self._ok({"user": user, "token": self._token(user, local_only=False)})
            actor = self._actor(token, request_context)
            if cmd == "auth.me":
                return self._ok(actor)
            if cmd == "auth.logout":
                self.service.auth_logout(actor)
                with self.lock:
                    self.sessions.pop(token, None)
                return self._ok(None)
            name = cmd.replace(".", "_")
            handler = getattr(self.service, name, None)
            if handler is None or name.startswith("_") or name == "seed_demo":
                raise QanunError("فرمان ناشناخته است.")
            result = handler(actor, **payload)
            if cmd == "backup.import":
                with self.lock:
                    self.sessions.clear()
            return self._ok(result)
        except PermissionDenied as error:
            return self._error("forbidden", str(error))
        except QanunError as error:
            return self._error("invalid", str(error))
        except sqlite3.IntegrityError:
            logging.exception("database constraint rejected an operation")
            return self._error("conflict", "این عملیات با داده‌های فعلی سازگار نیست.")
        except Exception:
            logging.error("unexpected server error\n%s", traceback.format_exc())
            return self._error("internal", "خطای داخلی سرور رخ داد.")


class Handler(BaseHTTPRequestHandler):
    api: Api = None

    def log_message(self, format, *args):
        logging.debug(format, *args)

    def _send(self, body, status=200):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        """Serve liveness and revision polling without authentication."""
        if self.path == "/health":
            self._send(self.api.health())
        elif self.path == "/revision":
            self._send({"ok": True, "revision": self.api.db.revision()})
        else:
            self._send({"ok": False, "error": {"code": "not_found", "message": "مسیر نامعتبر"}}, 404)

    def do_POST(self):
        """Decode one JSON-RPC body and write the JSON response."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        # Always drain the body first. Sending a response with unread request
        # bytes makes Windows reset the socket before the client reads it.
        body = self.rfile.read(length) if length > 0 else b""
        if self.path != "/rpc":
            self._send({"ok": False, "error": {"code": "not_found", "message": "مسیر نامعتبر"}}, 404)
            return
        try:
            request = json.loads(body or b"{}")
            if not isinstance(request, dict):
                # The RPC envelope must be a JSON object; reject arrays/scalars
                # here so they receive the same stable error envelope as bad JSON.
                raise ValueError("RPC request must be a JSON object")
            request_context = {
                "local_only": is_loopback_address(self.client_address[0]),
            }
            response = self.api.dispatch(request.get("token"), request.get("cmd"),
                                         request.get("payload") or {},
                                         context=request_context)
        except (ValueError, json.JSONDecodeError):
            response = {"ok": False, "error": {"code": "invalid", "message": "بدنهٔ درخواست معتبر نیست."}}
        self._send(response)


class Server:
    """Own the database, RPC API, and threaded HTTP listener.

    ``port=0`` asks the OS for a free port, which keeps tests isolated from
    the default 8765 port and from other running instances.
    """

    def __init__(self, db_path, host="127.0.0.1", port=8765, demo=False,
                 discovery_port=DISCOVERY_PORT, display_name=None,
                 enable_discovery=True, discovery_host="0.0.0.0"):
        self.db = Database(db_path)
        try:
            if display_name is not None:
                self.db.ensure_server_meta(display_name)
            self.service = Service(self.db)
            if demo:
                self.service.seed_demo()
            self.api = Api(self.db, self.service)
            handler = type("BoundHandler", (Handler,), {"api": self.api})
            self.httpd = ThreadingHTTPServer((host, port), handler)
        except Exception:
            # A failed bind or seed must not leak the SQLite connection when
            # the caller reports the startup error and exits.
            self.db.close()
            raise
        self.httpd.daemon_threads = True
        self.host = host
        self.thread = None
        self.discovery = None
        self.discovery_port = discovery_port if enable_discovery else None
        self._enable_discovery = enable_discovery
        self._discovery_host = discovery_host

    @property
    def port(self):
        return self.httpd.server_address[1]

    @property
    def local_url(self):
        """Return the loopback URL for the actual bound port."""
        return f"http://127.0.0.1:{self.port}"

    def wait_ready(self, timeout=5.0, poll_interval=0.05):
        """Wait until ``/health`` confirms that the HTTP listener is serving."""
        probe_host = str(self.host or "").strip()
        if probe_host in ("", "0.0.0.0", "::", "localhost"):
            probe_host = "127.0.0.1"
        if ":" in probe_host and not probe_host.startswith("["):
            probe_host = f"[{probe_host}]"
        url = f"http://{probe_host}:{self.port}/health"
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            remaining = deadline - time.monotonic()
            try:
                with open_direct(url, timeout=max(0.05, min(0.5, remaining))) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if isinstance(payload, dict) and payload.get("ok") is True:
                    return True
            except (OSError, TimeoutError, ValueError):
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(max(0.01, float(poll_interval)))

    def start(self):
        """Start serving in a daemon thread and return ``self`` for chaining."""
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        if not self.wait_ready():
            self.stop()
            raise RuntimeError("سرور محلی در زمان مقرر آماده نشد.")
        if self._enable_discovery:
            # UDP discovery is optional: a busy discovery port must not prevent
            # the HTTP server from serving clients on the configured TCP port.
            responder = DiscoveryResponder(
                self._discovery_metadata,
                host=self._discovery_host,
                port=self.discovery_port if self.discovery_port is not None else 0,
            )
            try:
                responder.start()
            except (OSError, OverflowError, ValueError) as error:
                logging.warning("UDP discovery responder did not start: %s", error)
                self.discovery_port = None
            else:
                self.discovery = responder
                self.discovery_port = responder.port
        return self

    def _discovery_metadata(self):
        """Return only public metadata for UDP discovery replies."""
        meta = self.db.server_meta()
        return {
            "protocol": PROTOCOL_VERSION,
            "server_id": meta["server_id"],
            "display_name": meta["display_name"],
            "db_label": self.db.path.name,
            "tcp_port": self.port,
            "app_version": APP_VERSION,
        }

    def stop(self):
        """Stop accepting requests, join the server thread, and close SQLite."""
        # Stop the responder first so clients cannot discover a server that is
        # already shutting down.
        if self.discovery is not None:
            self.discovery.stop()
            self.discovery = None
        if self.thread is not None:
            self.httpd.shutdown()
            self.thread.join(timeout=5)
            self.thread = None
        if self.httpd is not None:
            self.httpd.server_close()
        self.db.close()
