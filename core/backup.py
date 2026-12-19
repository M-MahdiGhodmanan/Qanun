"""Manager-only SQLite backup export and restore."""

from __future__ import annotations

import base64
from datetime import datetime

from .base import ServiceBase
from .common import PermissionDenied, QanunError


class BackupMixin(ServiceBase):
    """Consistent database snapshots encoded for the JSON-RPC transport."""

    def backup_export(self, actor):
        """Serialize a consistent SQLite snapshot as base64; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("تهیهٔ نسخهٔ پشتیبان فقط در اختیار مدیر است.")
        data = self.db.backup_bytes()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return {"filename": f"qanun-{stamp}.sqlite3",
                "data": base64.b64encode(data).decode("ascii")}

    def backup_import(self, actor, data):
        """Validate and restore a base64 SQLite snapshot; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("بازیابی اطلاعات فقط در اختیار مدیر است.")
        if not isinstance(data, str) or not data:
            raise QanunError("فایل پشتیبان انتخاب نشده است.")
        try:
            raw = base64.b64decode(data, validate=True)
        except (ValueError, TypeError):
            raise QanunError("فایل پشتیبان معتبر نیست.") from None
        self.db.restore_bytes(raw)
        return {"revision": self.db.revision()}
