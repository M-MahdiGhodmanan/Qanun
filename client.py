"""Small JSON client for the central Qanun service."""

from __future__ import annotations

import json
from urllib.error import URLError
from urllib.request import Request, urlopen

from service import QanunError


class Client:
    def __init__(self, base_url, timeout=20):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.token = None
        self.user = None
        self.revision = None

    def call(self, command, **payload):
        body = json.dumps({"cmd": command, "token": self.token, "payload": payload},
                          ensure_ascii=False).encode("utf-8")
        request = Request(self.base_url + "/rpc", data=body,
                          headers={"Content-Type": "application/json; charset=utf-8"})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except (URLError, OSError, TimeoutError) as error:
            raise QanunError(f"ارتباط با سرور برقرار نشد: {self.base_url}") from error
        if not result.get("ok"):
            message = result.get("error", {}).get("message", "درخواست انجام نشد.")
            raise QanunError(message)
        self.revision = result.get("revision")
        return result.get("data")

    def login(self, username, password):
        data = self.call("auth.login", username=username, password=password)
        self.token, self.user = data["token"], data["user"]
        return self.user

    def patient_login(self, national_id):
        data = self.call("auth.patient", national_id=national_id)
        self.token, self.user = data["token"], data["user"]
        return self.user

    def logout(self):
        if self.token:
            try:
                self.call("auth.logout")
            except QanunError:
                pass
        self.token = None
        self.user = None

    def server_revision(self):
        try:
            with urlopen(self.base_url + "/revision", timeout=5) as response:
                return json.loads(response.read().decode("utf-8")).get("revision")
        except (URLError, OSError, TimeoutError):
            return None
