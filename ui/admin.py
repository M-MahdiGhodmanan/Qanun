"""Manager-only pages: users, audit trail, and backup/restore."""

from __future__ import annotations

import base64

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QVBoxLayout,
)

from .common import (
    OPERATION_NAMES, ROLE_NAMES, Page, fa, fill_table, make_table,
    selected_row,
)


class UsersPage(Page):
    """Manager-only account administration and role assignment."""
    title = "کاربران"

    def build(self):
        row = self.lane()
        row.addStretch(1)
        row.addWidget(self.button("کاربر جدید", self.create, True))
        row.addWidget(self.button("ویرایش", self.edit))
        self.table = make_table([("نام", "full_name"), ("نام کاربری", "username"),
                                 ("نقش", lambda row: ROLE_NAMES.get(row["role"], row["role"]))])
        self.table.doubleClicked.connect(lambda _: self.edit())
        self.area.addWidget(self.table, 1)

    def load(self):
        self.window.call(lambda: self.client.call("users.list"), self.show_data)

    def show_data(self, rows):
        self.rows = rows
        fill_table(self.table, rows,
                   [("نام", "full_name"), ("نام کاربری", "username"),
                    ("نقش", lambda row: ROLE_NAMES.get(row["role"], row["role"]))])

    def create(self):
        # The sole manager is managed from the local admin tab, never through
        # staff user management.
        options = [(ROLE_NAMES[key], key) for key in ("pharmacist", "warehouseKeeper")]
        values = self.window.ask("کاربر جدید", [
            {"key": "full_name", "label": "نام و نام خانوادگی", "type": "text"},
            {"key": "username", "label": "نام کاربری", "type": "text"},
            {"key": "password", "label": "رمز عبور", "type": "password"},
            {"key": "role", "label": "نقش", "type": "choice", "options": options}])
        if values:
            self.window.call(lambda: self.client.call("users.create", **values),
                             lambda _result: self.load())

    def edit(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        options = [(ROLE_NAMES[key], key) for key in ("pharmacist", "warehouseKeeper")]
        values = self.window.ask("ویرایش کاربر", [
            {"key": "full_name", "label": "نام و نام خانوادگی", "type": "text"},
            {"key": "role", "label": "نقش", "type": "choice", "options": options},
            {"key": "password", "label": "رمز عبور جدید (اختیاری)", "type": "password"}], record)
        if values is None:
            return
        payload = {"user_id": record["user_id"], "full_name": values["full_name"],
                   "role": values["role"]}
        if values["password"]:
            payload["password"] = values["password"]
        self.window.call(lambda: self.client.call("users.update", **payload),
                         lambda _result: self.load())


class AuditPage(Page):
    """Manager-only read-only view of recorded write operations."""
    title = "رویدادهای سامانه"

    def build(self):
        row = self.lane()
        row.addStretch(1)
        row.addWidget(self.button("به‌روزرسانی", lambda: self.load()))
        self.table = make_table([("زمان", "occurred_at"), ("کاربر", "actor"),
                                 ("عملیات", lambda row: OPERATION_NAMES.get(
                                     row["operation_type"], row["operation_type"])),
                                 ("شرح", "description"),
                                 ("تغییر", lambda row: fa(row["quantity_delta"])),
                                 ("سری", lambda row: row["lot_number"] or "—")])
        self.area.addWidget(self.table, 1)

    def load(self):
        self.window.call(lambda: self.client.call("audit.list"), self.show_data)

    def show_data(self, rows):
        self.rows = rows
        fill_table(self.table, rows,
                   [("زمان", "occurred_at"), ("کاربر", "actor"),
                    ("عملیات", lambda row: OPERATION_NAMES.get(row["operation_type"],
                                                               row["operation_type"])),
                    ("شرح", "description"),
                    ("تغییر", lambda row: fa(row["quantity_delta"])),
                    ("سری", lambda row: row["lot_number"] or "—")])


class BackupPage(Page):
    """Manager-only database backup export and restore."""
    title = "پشتیبان‌گیری و بازیابی"

    def build(self):
        frame = QFrame()
        frame.setObjectName("card")
        frame.setAttribute(Qt.WA_StyledBackground, True)
        box = QVBoxLayout(frame)
        box.setContentsMargins(20, 16, 20, 16)
        note = QLabel(
            "داده‌های اصلی روی سیستم مدیر ذخیره می‌شود. پشتیبان یک فایل SQLite کامل است "
            "و بازیابی آن همهٔ نشست‌ها را می‌بندد؛ برای ادامه دوباره وارد شوید.")
        note.setWordWrap(True)
        box.addWidget(note)
        row = QHBoxLayout()
        row.addWidget(self.button("تهیهٔ نسخهٔ پشتیبان", self.export, True))
        row.addWidget(self.button("بازیابی از فایل", self.restore))
        row.addStretch(1)
        box.addLayout(row)
        self.area.addWidget(frame)
        self.area.addStretch(1)

    def load(self):
        pass

    def export(self):
        def save(result):
            path, _filter = QFileDialog.getSaveFileName(
                self, "ذخیرهٔ نسخهٔ پشتیبان", result["filename"], "SQLite (*.sqlite3)")
            if not path:
                return
            try:
                with open(path, "wb") as handle:
                    handle.write(base64.b64decode(result["data"]))
            except OSError as error:
                QMessageBox.critical(self, "ذخیره", str(error))
                return
            QMessageBox.information(self, "پشتیبان", "نسخهٔ پشتیبان ذخیره شد.")

        self.window.call(lambda: self.client.call("backup.export"), save)

    def restore(self):
        path, _filter = QFileDialog.getOpenFileName(
            self, "انتخاب فایل پشتیبان", "", "SQLite (*.sqlite3 *.db *.sqlite)")
        if not path:
            return
        try:
            with open(path, "rb") as handle:
                data = base64.b64encode(handle.read()).decode("ascii")
        except OSError as error:
            QMessageBox.critical(self, "خواندن", str(error))
            return
        if QMessageBox.question(self, "بازیابی",
                                "داده‌های فعلی با این پشتیبان جایگزین شوند؟") != QMessageBox.Yes:
            return

        def done(_result):
            QMessageBox.information(self, "بازیابی", "داده‌ها بازیابی شد. دوباره وارد شوید.")
            self.window.logout()

        self.window.call(lambda: self.client.call("backup.import", data=data), done)
