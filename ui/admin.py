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


USERS_COLUMNS = [
    ("نام", "full_name"), ("نام کاربری", "username"),
    ("نقش", lambda row: ROLE_NAMES.get(row["role"], row["role"])),
    ("وضعیت", lambda row: "فعال" if row.get("is_active", 1) == 1 else "غیرفعال"),
]


class UsersPage(Page):
    """Manager-only account administration and role assignment."""
    title = "کاربران"

    def build(self):
        row = self.lane()
        row.addStretch(1)
        row.addWidget(self.button("کاربر جدید", self.create, True))
        row.addWidget(self.button("ویرایش", self.edit))
        row.addWidget(self.button("غیرفعال‌سازی", self.deactivate))
        row.addWidget(self.button("فعال‌سازی", self.activate))
        row.addWidget(self.button("حذف", self.delete))
        self.table = make_table(USERS_COLUMNS)
        self.table.doubleClicked.connect(lambda _: self.edit())
        self.area.addWidget(self.table, 1)

    def load(self):
        self.window.call(lambda: self.client.call("users.list"), self.show_data)

    def show_data(self, rows):
        self.rows = rows
        fill_table(self.table, rows, USERS_COLUMNS)

    def _selected(self):
        record = selected_row(self.table, self.rows)
        if not record:
            QMessageBox.information(self, "کاربران", "ابتدا یک کاربر را انتخاب کنید.")
        return record

    def _confirm(self, title, text):
        return QMessageBox.question(
            self, title, text,
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No) == QMessageBox.Yes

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
        record = self._selected()
        if not record:
            return
        options = [(ROLE_NAMES[key], key) for key in ("pharmacist", "warehouseKeeper")]
        values = self.window.ask("ویرایش کاربر", [
            {"key": "full_name", "label": "نام و نام خانوادگی", "type": "text"},
            {"key": "username", "label": "نام کاربری", "type": "text"},
            {"key": "role", "label": "نقش", "type": "choice", "options": options},
            {"key": "password", "label": "رمز عبور جدید (اختیاری)", "type": "password"}], record)
        if values is None:
            return
        payload = {"user_id": record["user_id"], "full_name": values["full_name"],
                   "username": values["username"], "role": values["role"]}
        if values["password"]:
            payload["password"] = values["password"]
        self.window.call(lambda: self.client.call("users.update", **payload),
                         lambda _result: self.load())

    def deactivate(self):
        record = self._selected()
        if not record:
            return
        if record.get("is_active", 1) != 1:
            QMessageBox.information(
                self, "غیرفعال‌سازی",
                f"حساب {record['full_name']} ({record['username']}) از قبل غیرفعال است.")
            return
        if not self._confirm(
                "غیرفعال‌سازی کاربر",
                f"حساب {record['full_name']} ({record['username']}) غیرفعال شود؟\n"
                "نشست‌های فعال او فوراً بسته می‌شود و دیگر نمی‌تواند وارد شود؛ "
                "سابقه و نام کاربری او حفظ می‌شود."):
            return
        self.window.call(
            lambda: self.client.call("users.set_active", user_id=record["user_id"],
                                     is_active=False),
            lambda _result: self.load())

    def activate(self):
        record = self._selected()
        if not record:
            return
        if record.get("is_active", 1) == 1:
            QMessageBox.information(
                self, "فعال‌سازی",
                f"حساب {record['full_name']} ({record['username']}) از قبل فعال است.")
            return
        values = self.window.ask("فعال‌سازی کاربر", [
            {"key": "password",
             "label": "رمز عبور جدید (اختیاری؛ خالی یعنی رمز قبلی معتبر می‌شود)",
             "type": "password"}])
        if values is None:
            return

        def work():
            if values["password"]:
                self.client.call(
                    "users.update", user_id=record["user_id"],
                    full_name=record["full_name"], username=record["username"],
                    role=record["role"], password=values["password"])
            return self.client.call("users.set_active", user_id=record["user_id"],
                                    is_active=True)

        self.window.call(work, lambda _result: self.load())

    def delete(self):
        record = self._selected()
        if not record:
            return
        name = f"{record['full_name']} ({record['username']})"
        if record.get("has_history"):
            if record.get("is_active", 1) != 1:
                QMessageBox.information(
                    self, "حذف کاربر",
                    f"حساب {name} به دلیل داشتن سابقه قابل حذف قطعی نیست و "
                    "هم‌اکنون غیرفعال است؛ سابقه و نام کاربری او حفظ می‌شود.")
                return
            text = (f"حساب {name} دارای سابقه است و قابل حذف قطعی نیست.\n"
                    "به‌جای حذف، غیرفعال شود؟ نشست‌های فعال او فوراً بسته "
                    "می‌شود، دیگر نمی‌تواند وارد شود و سابقه و نام کاربری "
                    "او حفظ می‌شود.")
        else:
            text = (f"حساب {name} هیچ سابقه‌ای ندارد و به‌طور قطعی حذف "
                    "می‌شود؛ نام کاربری او آزاد خواهد شد. ادامه می‌دهید؟")
        if not self._confirm("حذف کاربر", text):
            return

        def done(result):
            outcome = (result or {}).get("outcome")
            if outcome == "deleted":
                message = f"حساب {name} حذف شد و نام کاربری آزاد شد."
            elif outcome == "deactivated":
                message = (f"حساب {name} غیرفعال شد؛ نشست‌های فعال بسته شد و "
                           "نام کاربری محفوظ می‌ماند.")
            else:
                message = f"حساب {name} از قبل غیرفعال بود."
            QMessageBox.information(self, "حذف کاربر", message)
            self.load()

        self.window.call(
            lambda: self.client.call("users.delete", user_id=record["user_id"]), done)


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
        if QMessageBox.question(
                self, "بازیابی",
                "داده‌های فعلی با این پشتیبان جایگزین شوند؟\n"
                "بازیابی، وضعیت کاربران (حذف، غیرفعال‌سازی و رمزها) را به "
                "زمان تهیهٔ پشتیبان برمی‌گرداند.",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return

        def done(_result):
            QMessageBox.information(self, "بازیابی", "داده‌ها بازیابی شد. دوباره وارد شوید.")
            self.window.logout()

        self.window.call(lambda: self.client.call("backup.import", data=data), done)
