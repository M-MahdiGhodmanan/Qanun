"""Small JSON client for the central Qanun service.

The client sends ``{"cmd", "token", "payload"}`` to ``/rpc`` and translates
both transport failures and server error envelopes into ``QanunError`` so
the GUI can show a single consistent error path.
"""

from __future__ import annotations

import json
from urllib.error import URLError
from urllib.request import Request

from http_transport import open_direct
from service import QanunError


class Client:
    """Stateful RPC client holding the current session token and user.

    ``base_url`` may be a host:port address or a full http(s) URL. The most
    recent server revision returned by any successful call is cached locally.
    """

    def __init__(self, base_url, timeout=20):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.token = None
        self.user = None
        self.revision = None

    def call(self, command, **payload):
        """Invoke one RPC command and return its ``data`` field.

        Raises ``QanunError`` for network/timeout errors and for server-side
        ``ok=False`` responses. A successful call updates ``self.revision``.
        """
        body = json.dumps({"cmd": command, "token": self.token, "payload": payload},
                          ensure_ascii=False).encode("utf-8")
        request = Request(self.base_url + "/rpc", data=body,
                          headers={"Content-Type": "application/json; charset=utf-8"})
        try:
            with open_direct(request, timeout=self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except (URLError, OSError, TimeoutError) as error:
            raise QanunError(f"ارتباط با سرور برقرار نشد: {self.base_url}") from error
        if not result.get("ok"):
            message = result.get("error", {}).get("message", "درخواست انجام نشد.")
            raise QanunError(message)
        self.revision = result.get("revision")
        return result.get("data")

    def login(self, username, password):
        """Authenticate a staff account and remember its token/user."""
        data = self.call("auth.login", username=username, password=password)
        self.token, self.user = data["token"], data["user"]
        return self.user

    def admin_status(self):
        """Read the local-only administrator state without creating a session."""
        return self.call("auth.admin_status")

    def admin_setup(self, username, password, full_name):
        """Create the sole local administrator and remember its session."""
        data = self.call(
            "auth.admin_setup", username=username, password=password, full_name=full_name)
        self.token, self.user = data["token"], data["user"]
        return self.user

    def admin_login(self, username, password):
        """Authenticate the local administrator and remember its session."""
        data = self.call("auth.admin_login", username=username, password=password)
        self.token, self.user = data["token"], data["user"]
        return self.user

    def patient_login(self, national_id):
        """Identify a patient by national ID and remember the session."""
        data = self.call("auth.patient", national_id=national_id)
        self.token, self.user = data["token"], data["user"]
        return self.user

    def logout(self):
        """Best-effort server logout, then always clear local session state."""
        if self.token:
            try:
                self.call("auth.logout")
            except QanunError:
                pass
        self.token = None
        self.user = None

    def health(self, timeout=None):
        """Fetch public server metadata from ``/health`` with validation."""
        request_timeout = self.timeout if timeout is None else timeout
        try:
            with open_direct(self.base_url + "/health", timeout=request_timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except (URLError, OSError, TimeoutError, ValueError) as error:
            raise QanunError(f"ارتباط با سرور برقرار نشد: {self.base_url}") from error
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise QanunError("پاسخ سلامت سرور معتبر نیست.")
        if result.get("revision") is not None:
            self.revision = result.get("revision")
        return result

    def server_revision(self):
        """Poll ``/revision`` for refresh checks; return ``None`` if unreachable."""
        try:
            with open_direct(self.base_url + "/revision", timeout=5) as response:
                return json.loads(response.read().decode("utf-8")).get("revision")
        except (URLError, OSError, TimeoutError):
            return None
