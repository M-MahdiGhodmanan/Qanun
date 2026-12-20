"""Central JSON service that owns the Qanun SQLite database.

The manager machine runs this threaded HTTP server. Desktop clients connect
over the local network and call dotted RPC commands such as ``sales.commit``.
Sessions live only in memory and expire after ``SESSION_SECONDS``; the server
is intended for a trusted pharmacy LAN and does not provide TLS.
"""

from __future__ import annotations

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
from service import PermissionDenied, QanunError, Service


# Absolute session lifetime from login (12 hours). Tokens are random URL-safe
# strings and are invalidated on logout or after a database restore.
SESSION_SECONDS = 12 * 60 * 60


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

    def _token(self, user):
        """Issue an unguessable session token bound to a public user record."""
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.sessions[token] = {"user": user, "expires": time.time() + SESSION_SECONDS}
        return token

    def _actor(self, token):
        """Resolve a live token to an actor, rejecting missing/expired sessions."""
        if not isinstance(token, str) or not token:
            raise PermissionDenied("ابتدا وارد سامانه شوید.")
        with self.lock:
            entry = self.sessions.get(token)
            if entry is None or entry["expires"] < time.time():
                self.sessions.pop(token, None)
                raise PermissionDenied("نشست شما منقضی شده است. دوباره وارد شوید.")
            return dict(entry["user"])

    def dispatch(self, token, cmd, payload):
        """Authenticate and execute one RPC command.

        Public commands are limited to ``auth.login`` and ``auth.patient``.
        Every other command requires a valid token. Dotted command names map
        to ``Service`` snake_case methods; private helpers and ``seed_demo``
        are not remotely callable. ``backup.import`` clears all sessions after
        restoring a snapshot because user identities may no longer match.
        """
        try:
            if not isinstance(cmd, str) or not isinstance(payload, dict):
                raise QanunError("درخواست معتبر نیست.")
            if cmd == "auth.login":
                user = self.service.auth_login(payload.get("username"), payload.get("password"))
                return self._ok({"user": user, "token": self._token(user)})
            if cmd == "auth.patient":
                user = self.service.auth_patient(payload.get("national_id"))
                return self._ok({"user": user, "token": self._token(user)})
            actor = self._actor(token)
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
            response = self.api.dispatch(request.get("token"), request.get("cmd"),
                                         request.get("payload") or {})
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
        self.thread = None
        self.discovery = None
        self.discovery_port = discovery_port if enable_discovery else None
        self._enable_discovery = enable_discovery
        self._discovery_host = discovery_host

    @property
    def port(self):
        return self.httpd.server_address[1]

    def start(self):
        """Start serving in a daemon thread and return ``self`` for chaining."""
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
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
        self.httpd.server_close()
        self.db.close()
