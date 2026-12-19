"""Qanun desktop client: one window, role-aware pages over the LAN service."""

from __future__ import annotations

import base64
import itertools
import threading

from PySide6.QtCore import QDate, QObject, Qt, QTimer, Signal, Slot
from PySide6.QtGui import QColor, QPixmap, QRegularExpressionValidator, QTextDocument
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDateEdit, QDialog,
    QDialogButtonBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QSpinBox,
    QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QTextEdit,
    QVBoxLayout, QWidget,
)

from client import Client
from service import QanunError
from ui_theme import ASSETS, COLORS, nav_icon


ROLE_NAMES = {"manager": "مدیر", "pharmacist": "داروساز",
              "warehouseKeeper": "انباردار", "patient": "بیمار"}
CATEGORY_NAMES = {"OTC": "بدون نسخه", "prescription": "نسخه‌ای", "controlled": "کنترل‌شده"}
LOCATION_KIND_NAMES = {"warehouse": "انبار", "section": "بخش", "shelf": "قفسه"}
DIRECTION_NAMES = {"oneWay": "یک‌طرفه", "twoWay": "دوطرفه"}
WASTE_NAMES = {"pending": "در انتظار تأیید", "final": "تأییدشده"}
OUTCOME_NAMES = {"restock": "بازگشت به قفسه", "waste": "ضایعات"}
CONDITION_NAMES = {"sound": "سالم", "damaged": "آسیب‌دیده"}
OPERATION_NAMES = {
    "login": "ورود", "logout": "خروج", "sale": "فروش", "receipt": "ورود کالا",
    "non_sale_exit": "خروج غیرفروش", "return": "مرجوعی", "waste_request": "درخواست ضایعات",
    "waste_finalize": "تأیید ضایعات", "waste_direct": "ضایعات مستقیم",
    "price_change": "تغییر قیمت", "drug_create": "ثبت دارو", "drug_update": "ویرایش دارو",
    "drug_archive": "غیرفعال‌سازی دارو", "substitution_set": "تعریف جایگزین",
    "substitution_remove": "حذف جایگزین", "user_create": "ایجاد کاربر",
    "user_update": "ویرایش کاربر", "shelf_create": "ثبت قفسه", "batch_move": "جابه‌جایی سری",
    "notice_send": "ارسال پیام", "notice_reply": "پاسخ پیام", "work_report": "گزارش کار",
    "patient_login": "ورود بیمار", "backup_import": "بازیابی پشتیبان",
    "backup_export": "تهیهٔ پشتیبان",
}
PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
LATIN_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def fa(value):
    return "" if value is None else str(value).translate(LATIN_DIGITS)


def money(value):
    return "" if value is None else fa(f"{int(value):,}")


def digits_of(text):
    return str(text).translate(PERSIAN_DIGITS).replace(",", "").strip()


def to_int(text):
    value = digits_of(text)
    return int(value) if value.isdigit() else 0


def optional_int(text):
    value = digits_of(text)
    return int(value) if value.isdigit() else None


def base_url(text):
    text = text.strip().rstrip("/")
    if not text:
        raise ValueError
    if not text.startswith(("http://", "https://")):
        text = "http://" + text
    if ":" not in text.split("://", 1)[1]:
        text += ":8765"
    return text


def make_table(columns):
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels([column[0] for column in columns])
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setWordWrap(False)
    table.setShowGrid(False)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(34)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    return table


def fill_table(table, rows, columns):
    table.setRowCount(len(rows))
    for index, row in enumerate(rows):
        for column, (_, key) in enumerate(columns):
            value = key(row) if callable(key) else row.get(key)
            item = QTableWidgetItem("" if value is None else str(value))
            item.setTextAlignment(Qt.AlignCenter)
            table.setItem(index, column, item)


def selected_row(table, rows):
    index = table.currentRow()
    return rows[index] if 0 <= index < len(rows) else None


def fill_combo(combo, rows, label, value, blank=None):
    combo.blockSignals(True)
    combo.clear()
    if blank is not None:
        combo.addItem(blank, None)
    for row in rows:
        combo.addItem(label(row), value(row))
    combo.blockSignals(False)


def tint_expiry(table, rows, column):
    """Colour the expiry cell by the fixed FR-08 thresholds."""
    for index, row in enumerate(rows):
        days = row.get("days_left")
        item = table.item(index, column)
        if days is None or item is None:
            continue
        if days <= 30:
            item.setForeground(QColor(COLORS["red"]))
        elif days <= 60:
            item.setForeground(QColor(COLORS["amber"]))


class Form(QDialog):
    """Small declarative form dialog."""

    def __init__(self, parent, title, fields, data=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(470)
        self.fields = fields
        self.inputs = {}
        data = data or {}
        outer = QVBoxLayout(self)
        grid = QFormLayout()
        grid.setLabelAlignment(Qt.AlignRight)
        grid.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        for field in fields:
            kind = field["type"]
            value = data.get(field["key"], field.get("default"))
            if kind in ("text", "password", "int", "int?", "money"):
                widget = QLineEdit()
                if kind in ("int", "int?", "money"):
                    widget.setValidator(QRegularExpressionValidator("[0-9۰-۹,]{0,18}"))
                if kind == "password":
                    widget.setEchoMode(QLineEdit.Password)
                if value not in (None, ""):
                    widget.setText(str(value))
            elif kind == "multiline":
                widget = QTextEdit()
                widget.setFixedHeight(96)
                widget.setPlainText(str(value or ""))
            elif kind == "date":
                widget = QDateEdit(calendarPopup=True)
                widget.setDisplayFormat("yyyy-MM-dd")
                widget.setLayoutDirection(Qt.LeftToRight)
                parsed = QDate.fromString(str(value or ""), "yyyy-MM-dd")
                widget.setDate(parsed if parsed.isValid() else (value or QDate.currentDate().addYears(1)))
            elif kind == "choice":
                widget = QComboBox()
                for label, option in field["options"]:
                    widget.addItem(label, option)
                index = widget.findData(value)
                if index >= 0:
                    widget.setCurrentIndex(index)
            elif kind == "checks":
                widget = QWidget()
                box = QVBoxLayout(widget)
                box.setContentsMargins(0, 0, 0, 0)
                widget.boxes = []
                for label, option in field["options"]:
                    check = QCheckBox(label)
                    check.value = option
                    check.setChecked(option in (value or []))
                    box.addWidget(check)
                    widget.boxes.append(check)
            else:
                widget = QCheckBox(field.get("caption", ""))
                widget.setChecked(bool(value))
            self.inputs[field["key"]] = widget
            grid.addRow(field["label"], widget)
        outer.addLayout(grid)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("ثبت")
        buttons.button(QDialogButtonBox.Ok).setObjectName("primary")
        buttons.button(QDialogButtonBox.Cancel).setText("انصراف")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def values(self):
        result = {}
        for field in self.fields:
            key, kind = field["key"], field["type"]
            widget = self.inputs[key]
            if kind in ("text", "password"):
                result[key] = widget.text().strip()
            elif kind == "multiline":
                result[key] = widget.toPlainText().strip()
            elif kind == "int":
                result[key] = to_int(widget.text())
            elif kind == "int?":
                result[key] = optional_int(widget.text())
            elif kind == "money":
                result[key] = to_int(widget.text())
            elif kind == "date":
                result[key] = widget.date().toString("yyyy-MM-dd")
            elif kind == "choice":
                result[key] = widget.currentData()
            elif kind == "checks":
                result[key] = [box.value for box in widget.boxes if box.isChecked()]
            else:
                result[key] = widget.isChecked()
        return result


def print_invoice(parent, detail):
    header, lines = detail["header"], detail["lines"]
    rows = "".join(
        f"<tr><td>{line['brand_name']}</td><td>{fa(line['quantity'])}</td>"
        f"<td>{money(line['unit_sale_price'])}</td>"
        f"<td>{money(line['quantity'] * line['unit_sale_price'])}</td></tr>"
        for line in lines)
    html = (
        "<html dir='rtl'><body style=\"font-family:'Vazirmatn';\">"
        "<h2>داروخانهٔ قانون</h2>"
        f"<p>فاکتور {header['invoice_no']} — {header['issued_at']}</p>"
        f"<p>صادرکننده: {header['issuer']} — کد ملی بیمار: "
        f"{header.get('patient_national_id') or '—'}</p>"
        "<table border='1' cellspacing='0' cellpadding='5' width='100%'>"
        "<tr><th>دارو</th><th>تعداد</th><th>قیمت واحد (ریال)</th><th>جمع (ریال)</th></tr>"
        f"{rows}<tr><td colspan='3'>جمع کل</td><td>{money(detail['total'])}</td></tr>"
        "</table></body></html>")
    document = QTextDocument()
    document.setHtml(html)
    printer = QPrinter(QPrinter.HighResolution)
    dialog = QPrintDialog(printer, parent)
    if dialog.exec():
        document.print_(printer)


class Page(QWidget):
    title = ""
    auto_refresh = True

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.client = window.client
        self.role = window.user["role"]
        self.rows = []
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 14, 22, 14)
        root.setSpacing(9)
        heading = QLabel(self.title)
        heading.setObjectName("title")
        root.addWidget(heading)
        self.area = QVBoxLayout()
        self.area.setSpacing(9)
        root.addLayout(self.area, 1)
        self.build()

    def build(self):
        raise NotImplementedError

    def load(self):
        raise NotImplementedError

    def button(self, text, slot, primary=False):
        button = QPushButton(text)
        button.setCursor(Qt.PointingHandCursor)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(lambda checked=False, target=slot: target())
        return button

    def lane(self):
        row = QHBoxLayout()
        self.area.addLayout(row)
        return row
class LoginPage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.setObjectName("canvas")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        form_column = QVBoxLayout()
        form_column.setContentsMargins(40, 40, 40, 40)
        card = QFrame()
        card.setObjectName("loginForm")
        card.setAttribute(Qt.WA_StyledBackground, True)
        card.setMaximumWidth(430)
        box = QVBoxLayout(card)
        box.setContentsMargins(26, 24, 26, 24)
        box.setSpacing(10)
        title = QLabel("قانون")
        title.setObjectName("title")
        subtitle = QLabel("سامانهٔ یکپارچهٔ داروخانه")
        subtitle.setObjectName("muted")
        box.addWidget(title)
        box.addWidget(subtitle)
        box.addWidget(QLabel("نشانی سرور"))
        self.address = QLineEdit(window.default_address)
        box.addWidget(self.address)
        hint = QLabel("روی سیستم مدیر نشانی 127.0.0.1 و روی سیستم‌های دیگر IP مدیر را وارد کنید.")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        box.addWidget(hint)
        self.tabs = QTabWidget()
        staff = QWidget()
        staff_box = QFormLayout(staff)
        staff_box.setLabelAlignment(Qt.AlignRight)
        self.username = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        staff_box.addRow("نام کاربری", self.username)
        staff_box.addRow("رمز عبور", self.password)
        patient = QWidget()
        patient_box = QFormLayout(patient)
        patient_box.setLabelAlignment(Qt.AlignRight)
        self.national_id = QLineEdit()
        patient_box.addRow("کد ملی", self.national_id)
        self.tabs.addTab(staff, "کارمندان")
        self.tabs.addTab(patient, "بیماران")
        box.addWidget(self.tabs)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setStyleSheet(f"color: {COLORS['red']};")
        box.addWidget(self.error)
        self.enter = QPushButton("ورود")
        self.enter.setObjectName("primary")
        self.enter.clicked.connect(lambda: self.submit())
        box.addWidget(self.enter)
        form_column.addStretch(1)
        form_column.addWidget(card)
        form_column.addStretch(1)
        outer.addLayout(form_column, 2)
        photo = QLabel()
        picture = QPixmap(str(ASSETS / "pharmacy.jpg"))
        if not picture.isNull():
            photo.setPixmap(picture.scaled(620, 920, Qt.KeepAspectRatioByExpanding,
                                           Qt.SmoothTransformation))
        photo.setMinimumWidth(360)
        outer.addWidget(photo, 3)
        self.username.returnPressed.connect(self.submit)
        self.password.returnPressed.connect(self.submit)
        self.national_id.returnPressed.connect(self.submit)

    def submit(self):
        try:
            base = base_url(self.address.text())
        except ValueError:
            self.error.setText("نشانی سرور را وارد کنید.")
            return
        self.window.client = Client(base)
        self.error.setText("")
        self.enter.setEnabled(False)
        self.enter.setText("در حال اتصال…")
        if self.tabs.currentIndex() == 0:
            work = lambda: self.window.client.login(self.username.text().strip(),
                                                    self.password.text())
        else:
            work = lambda: self.window.client.patient_login(self.national_id.text().strip())

        def done(user, error):
            self.enter.setEnabled(True)
            self.enter.setText("ورود")
            if error is not None:
                self.error.setText(str(error) if isinstance(error, QanunError) else f"خطا: {error}")
                return
            self.window.attach(user)

        self.window.run(work, done)

    def reset(self):
        self.password.clear()
        self.national_id.clear()
        self.error.setText("")
        self.enter.setEnabled(True)
        self.enter.setText("ورود")


class DashboardPage(Page):
    title = "داشبورد"

    def build(self):
        metrics = QHBoxLayout()
        self.area.addLayout(metrics)
        self.drugs_value = self.metric_card(metrics, "اقلام دارویی")
        self.units_value = self.metric_card(metrics, "واحد موجود")
        self.waste_value = self.metric_card(metrics, "ضایعات در انتظار")
        tables = QHBoxLayout()
        self.area.addLayout(tables, 1)
        near_box = QVBoxLayout()
        near_title = QLabel("نزدیک به انقضا")
        near_title.setObjectName("subhead")
        near_box.addWidget(near_title)
        self.near = make_table([("دارو", "brand_name"), ("سری", "lot_number"),
                                ("انقضا", "expiry_date"), ("موجودی", "physical_qty"),
                                ("قفسه", "shelf_name")])
        near_box.addWidget(self.near)
        low_box = QVBoxLayout()
        low_title = QLabel("کمبود موجودی")
        low_title.setObjectName("subhead")
        low_box.addWidget(low_title)
        self.low = make_table([("دارو", "brand_name"), ("موجودی", "stock"), ("حداقل", "min_stock")])
        low_box.addWidget(self.low)
        tables.addLayout(near_box, 3)
        tables.addLayout(low_box, 2)

    def metric_card(self, row, caption):
        card = QFrame()
        card.setObjectName("card")
        card.setAttribute(Qt.WA_StyledBackground, True)
        box = QVBoxLayout(card)
        box.setContentsMargins(18, 12, 18, 12)
        value = QLabel("—")
        value.setObjectName("metric")
        label = QLabel(caption)
        label.setObjectName("muted")
        box.addWidget(value)
        box.addWidget(label)
        row.addWidget(card)
        return value

    def load(self):
        self.window.call(lambda: self.client.call("dashboard"), self.show_data)

    def show_data(self, data):
        self.drugs_value.setText(fa(data["drugs"]))
        self.units_value.setText(fa(data["units"]))
        self.waste_value.setText(fa(data["pending_waste"]))
        fill_table(self.near, data["near"], [("", "brand_name"), ("", "lot_number"),
                                             ("", "expiry_date"), ("", "physical_qty"),
                                             ("", "shelf_name")])
        self.near.setHorizontalHeaderLabels(["دارو", "سری", "انقضا", "موجودی", "قفسه"])
        tint_expiry(self.near, data["near"], 2)
        fill_table(self.low, data["low"], [("", "brand_name"), ("", "stock"), ("", "min_stock")])
        self.low.setHorizontalHeaderLabels(["دارو", "موجودی", "حداقل"])


CATALOG_COLUMNS = [("کد", "drug_code"), ("نام", "brand_name"), ("ژنریک", "generic_name"),
                   ("دسته", lambda row: CATEGORY_NAMES.get(row["category"], row["category"])),
                   ("قیمت", lambda row: money(row["official_price"])),
                   ("موجودی", "stock"), ("حداقل", "min_stock"),
                   ("سقف", lambda row: fa(row["max_purchase_qty"]) if row["max_purchase_qty"] else "—"),
                   ("وضعیت", lambda row: "فعال" if row["active"] else "غیرفعال")]


class CatalogPage(Page):
    title = "داروها"

    def build(self):
        row = self.lane()
        self.search = QLineEdit()
        self.search.setPlaceholderText("جستجوی نام، کد یا بارکد")
        row.addWidget(self.search, 1)
        if self.role in ("pharmacist", "manager"):
            row.addWidget(self.button("داروی جدید", lambda: self.edit(None), True))
        row.addWidget(self.button("ویرایش", self.edit_selected))
        row.addWidget(self.button("سری‌ها", self.show_batches))
        if self.role == "manager":
            row.addWidget(self.button("قیمت", self.set_price))
        row.addWidget(self.button("جایگزین‌ها", self.alternatives))
        if self.role in ("pharmacist", "manager"):
            row.addWidget(self.button("غیرفعال‌سازی", self.deactivate))
        self.table = make_table(CATALOG_COLUMNS)
        self.table.doubleClicked.connect(lambda _: self.edit(selected_row(self.table, self.rows)))
        self.area.addWidget(self.table, 1)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(350)
        self.timer.timeout.connect(self.load)
        self.search.textChanged.connect(lambda _: self.timer.start())
        self.profiles = []

    def load(self):
        query = self.search.text().strip()

        def work():
            return {"drugs": self.client.call("drugs.list", query=query),
                    "profiles": self.client.call("profiles.list")}

        self.window.call(work, self.show_data)

    def show_data(self, data):
        self.profiles = data["profiles"]
        self.rows = data["drugs"]
        fill_table(self.table, self.rows, CATALOG_COLUMNS)

    def drug_fields(self):
        fields = [
            {"key": "drug_code", "label": "کد دارو", "type": "text"},
            {"key": "barcode", "label": "بارکد", "type": "text"},
            {"key": "brand_name", "label": "نام تجاری", "type": "text"},
            {"key": "generic_name", "label": "نام ژنریک", "type": "text"},
            {"key": "manufacturer", "label": "شرکت سازنده", "type": "text"},
            {"key": "dose", "label": "دوز", "type": "text"},
            {"key": "form", "label": "شکل دارویی", "type": "text"},
            {"key": "category", "label": "دسته", "type": "choice",
             "options": [(label, key) for key, label in CATEGORY_NAMES.items()]},
            {"key": "storage_profile_id", "label": "شرایط نگهداری", "type": "choice",
             "options": [(profile["conditions"], profile["profile_id"]) for profile in self.profiles]},
        ]
        if self.role == "manager":
            fields += [
                {"key": "official_price", "label": "قیمت مصوب (ریال)", "type": "money"},
                {"key": "min_stock", "label": "حداقل موجودی", "type": "int"},
                {"key": "max_purchase_qty", "label": "سقف خرید", "type": "int?"},
            ]
        fields.append({"key": "is_active", "label": "فعال", "type": "check", "default": True})
        return fields

    def edit(self, record):
        if self.role not in ("pharmacist", "manager"):
            QMessageBox.information(self, "دسترسی", "ویرایش دارو فقط برای داروساز و مدیر است.")
            return
        title = "ویرایش دارو" if record else "داروی جدید"
        values = self.window.ask(title, self.drug_fields(), record)
        if values is None:
            return
        if record:
            self.window.call(lambda: self.client.call("drugs.update", drug_id=record["drug_id"],
                                                      data=values), self.reload)
        else:
            self.window.call(lambda: self.client.call("drugs.create", data=values), self.reload)

    def edit_selected(self):
        record = selected_row(self.table, self.rows)
        if record:
            self.edit(record)

    def reload(self, _result=None):
        self.load()

    def set_price(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        values = self.window.ask(f"قیمت {record['brand_name']}",
                                 [{"key": "price", "label": "قیمت مصوب (ریال)", "type": "money",
                                   "default": record["official_price"]}])
        if values:
            self.window.call(lambda: self.client.call("drugs.set_price", drug_id=record["drug_id"],
                                                      price=values["price"]), self.reload)

    def deactivate(self):
        record = selected_row(self.table, self.rows)
        if not record or not record["active"]:
            return
        if QMessageBox.question(self, "غیرفعال‌سازی",
                                f"داروی {record['brand_name']} غیرفعال شود؟") != QMessageBox.Yes:
            return
        self.window.call(lambda: self.client.call("drugs.deactivate", drug_id=record["drug_id"]),
                         self.reload)

    def alternatives(self):
        record = selected_row(self.table, self.rows)
        if not record or self.role not in ("pharmacist", "manager"):
            return
        AlternativesDialog(self.window, record, self.rows).exec()

    def show_batches(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        self.window.call(lambda: self.client.call("drugs.detail", drug_id=record["drug_id"]),
                         lambda data: BatchDialog(self.window, record, data["batches"]).exec())


class AlternativesDialog(QDialog):
    columns = [("داروی جایگزین", "other_name"),
               ("نوع", lambda row: DIRECTION_NAMES.get(row["direction"], row["direction"]))]

    def __init__(self, window, drug, drugs):
        super().__init__(window)
        self.window = window
        self.client = window.client
        self.drug = drug
        self.drugs = [item for item in drugs if item["drug_id"] != drug["drug_id"]]
        self.rows = []
        self.setWindowTitle(f"جایگزین‌های {drug['brand_name']}")
        self.resize(560, 520)
        outer = QVBoxLayout(self)
        self.table = make_table(self.columns)
        outer.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.other = QComboBox()
        fill_combo(self.other, self.drugs, lambda item: item["brand_name"],
                   lambda item: item["drug_id"])
        self.direction = QComboBox()
        self.direction.addItem("یک‌طرفه", "oneWay")
        self.direction.addItem("دوطرفه", "twoWay")
        row.addWidget(self.other, 2)
        row.addWidget(self.direction, 1)
        row.addWidget(self.button("افزودن", self.add))
        row.addWidget(self.button("حذف انتخاب", self.remove))
        outer.addLayout(row)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.button(QDialogButtonBox.Close).setText("بستن")
        close.rejected.connect(self.reject)
        outer.addWidget(close)
        self.reload()

    def button(self, text, slot):
        button = QPushButton(text)
        button.clicked.connect(lambda checked=False, target=slot: target())
        return button

    def reload(self, _result=None):
        self.window.call(lambda: self.client.call("substitutions.list",
                                                  drug_id=self.drug["drug_id"]), self.show_rows)

    def show_rows(self, rows):
        self.rows = rows
        fill_table(self.table, rows, self.columns)

    def add(self):
        other = self.other.currentData()
        if other is None:
            return
        self.window.call(lambda: self.client.call(
            "substitutions.set", original_drug_id=self.drug["drug_id"],
            alternative_drug_id=other, direction=self.direction.currentData()), self.reload)

    def remove(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        self.window.call(lambda: self.client.call(
            "substitutions.remove", original_drug_id=self.drug["drug_id"],
            alternative_drug_id=record["other_id"]), self.reload)


class BatchDialog(QDialog):
    def __init__(self, window, drug, batches):
        super().__init__(window)
        self.setWindowTitle(f"سری‌های {drug['brand_name']}")
        self.resize(720, 460)
        outer = QVBoxLayout(self)
        table = make_table(BATCH_COLUMNS)
        fill_table(table, batches, BATCH_COLUMNS)
        tint_expiry(table, batches, 1)
        outer.addWidget(table, 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.button(QDialogButtonBox.Close).setText("بستن")
        close.rejected.connect(self.reject)
        outer.addWidget(close)
BATCH_COLUMNS = [("سری", "lot_number"), ("انقضا", "expiry_date"),
                 ("روز مانده", lambda row: fa(row["days_left"])),
                 ("موجودی", "physical_qty"), ("قفسه", "shelf_name"),
                 ("وضعیت", lambda row: "قابل فروش" if row["sellable"] else "غیرقابل فروش"),
                 ("خرید", lambda row: money(row["purchase_price"]))]


class StockPage(Page):
    title = "انبار و قفسه‌ها"

    def build(self):
        self.drugs = []
        self.batches = []
        self.shelves = []
        self.profiles = []
        self.locations = []
        self.tabs = QTabWidget()
        self.area.addWidget(self.tabs, 1)
        batch_tab = QWidget()
        batch_box = QVBoxLayout(batch_tab)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("جستجو یا اسکن بارکد")
        self.search.textChanged.connect(lambda _: self.filter_drugs())
        row.addWidget(self.search, 2)
        self.drug_combo = QComboBox()
        self.drug_combo.setMinimumWidth(260)
        self.drug_combo.currentIndexChanged.connect(lambda _: self.load_batches())
        row.addWidget(QLabel("دارو"))
        row.addWidget(self.drug_combo, 1)
        if self.role in ("warehouseKeeper", "manager"):
            row.addWidget(self.button("ورود کالا", self.receive, True))
            row.addWidget(self.button("جابه‌جایی", self.move))
            row.addWidget(self.button("خروج غیرفروش", self.exit))
        if self.role == "pharmacist":
            row.addWidget(self.button("درخواست ضایعات", self.request_waste))
        if self.role == "manager":
            row.addWidget(self.button("ضایعات مستقیم", self.direct_waste))
        batch_box.addLayout(row)
        self.batch_table = make_table(BATCH_COLUMNS)
        batch_box.addWidget(self.batch_table, 1)
        self.tabs.addTab(batch_tab, "سری‌ها")
        location_tab = QWidget()
        location_box = QVBoxLayout(location_tab)
        location_row = QHBoxLayout()
        location_row.addStretch(1)
        if self.role in ("warehouseKeeper", "manager"):
            location_row.addWidget(self.button("محل جدید", self.create_location, True))
        location_box.addLayout(location_row)
        self.location_table = make_table([("نام", "name"), ("نوع", "kind"),
                                          ("موجودی", "units"), ("شرایط", "profile_ids")])
        location_box.addWidget(self.location_table, 1)
        self.tabs.addTab(location_tab, "قفسه‌ها")

    def load(self):
        def work():
            return {"drugs": self.client.call("drugs.list"),
                    "locations": self.client.call("locations.list"),
                    "profiles": self.client.call("profiles.list")}

        self.window.call(work, self.show_data)

    def show_data(self, data):
        self.drugs = data["drugs"]
        self.locations = data["locations"]
        self.profiles = data["profiles"]
        self.filter_drugs()
        fill_table(self.location_table, self.locations,
                   [("نام", "name"),
                    ("نوع", lambda row: LOCATION_KIND_NAMES.get(row["kind"], row["kind"])),
                    ("موجودی", "units"), ("شرایط", "profile_ids")])

    def filter_drugs(self):
        query = self.search.text().strip()
        rows = [row for row in self.drugs
                if not query or query in row["brand_name"] or query in row["generic_name"]
                or query in row["drug_code"] or query in row["barcode"]]
        current = self.drug_combo.currentData()
        fill_combo(self.drug_combo, rows,
                   lambda item: f"{item['brand_name']} ({item['drug_code']})",
                   lambda item: item["drug_id"])
        index = self.drug_combo.findData(current)
        self.drug_combo.setCurrentIndex(index if index >= 0 else 0)
        self.load_batches()

    def load_batches(self):
        drug_id = self.drug_combo.currentData()
        if drug_id is None:
            self.batches = []
            fill_table(self.batch_table, [], BATCH_COLUMNS)
            return

        def work():
            return {"batches": self.client.call("stock.batches", drug_id=drug_id),
                    "shelves": self.client.call("locations.suggest", drug_id=drug_id)}

        def done(data):
            self.batches = data["batches"]
            self.shelves = data["shelves"]
            fill_table(self.batch_table, self.batches, BATCH_COLUMNS)
            tint_expiry(self.batch_table, self.batches, 1)

        self.window.call(work, done)

    def batch(self):
        record = selected_row(self.batch_table, self.batches)
        if not record:
            QMessageBox.information(self, "انتخاب", "ابتدا یک سری را انتخاب کنید.")
        return record

    def shelf_options(self):
        return [(f"{shelf['name']} (خالی)" if shelf.get("is_empty") else shelf["name"],
                 shelf["location_id"]) for shelf in self.shelves]

    def receive(self):
        drug = self.drug_combo.currentData()
        if drug is None:
            return
        if not self.shelves:
            QMessageBox.warning(self, "قفسه", "برای این دارو قفسهٔ سازگار تعریف نشده است.")
            return
        values = self.window.ask("ورود کالا", [
            {"key": "lot_number", "label": "شماره سری", "type": "text"},
            {"key": "expiry_date", "label": "تاریخ انقضا", "type": "date"},
            {"key": "quantity", "label": "تعداد", "type": "int"},
            {"key": "purchase_price", "label": "قیمت خرید (ریال)", "type": "money"},
            {"key": "supplier", "label": "تأمین‌کننده", "type": "text"},
            {"key": "shelf_id", "label": "قفسه", "type": "choice", "options": self.shelf_options()},
        ])
        if values is None:
            return
        self.window.call(lambda: self.client.call("stock.receive", drug_id=drug, **values),
                         self.received)

    def received(self, result):
        if result.get("warning"):
            QMessageBox.information(self, "هشدار", result["warning"])
        self.load_batches()

    def move(self):
        record = self.batch()
        if not record:
            return
        options = self.shelf_options()
        if not options:
            return
        values = self.window.ask("جابه‌جایی سری", [
            {"key": "shelf_id", "label": "قفسهٔ مقصد", "type": "choice", "options": options,
             "default": record["shelf_id"]}])
        if values:
            self.window.call(lambda: self.client.call(
                "locations.move_batch", receipt_id=record["receipt_id"],
                shelf_id=values["shelf_id"]), self.after_write)

    def exit(self):
        drug = self.drug_combo.currentData()
        if drug is None:
            return
        options = [("خودکار (نزدیک‌ترین انقضا)", None)]
        options += [(f"{batch['lot_number']} — {batch['shelf_name']} — {batch['expiry_date']}",
                     batch["receipt_id"]) for batch in self.batches if batch["sellable"]]
        values = self.window.ask("خروج غیرفروش", [
            {"key": "quantity", "label": "تعداد", "type": "int", "default": 1},
            {"key": "exit_type", "label": "نوع خروج", "type": "text", "default": "مصرف داخلی"},
            {"key": "reason", "label": "دلیل", "type": "text"},
            {"key": "receipt_id", "label": "سری", "type": "choice", "options": options},
        ])
        if values:
            self.window.call(lambda: self.client.call(
                "stock.exit", drug_id=drug, **values), self.after_write)

    def request_waste(self):
        record = self.batch()
        if not record:
            return
        values = self.window.ask("درخواست ضایعات", [
            {"key": "quantity", "label": "تعداد", "type": "int", "default": 1},
            {"key": "reason", "label": "دلیل", "type": "text"}])
        if values:
            self.window.call(lambda: self.client.call(
                "waste.request", receipt_id=record["receipt_id"], **values), self.after_write)

    def direct_waste(self):
        record = self.batch()
        if not record:
            return
        values = self.window.ask("ثبت ضایعات مستقیم", [
            {"key": "quantity", "label": "تعداد", "type": "int", "default": 1},
            {"key": "reason", "label": "دلیل", "type": "text"}])
        if values:
            self.window.call(lambda: self.client.call(
                "waste.create", receipt_id=record["receipt_id"], **values), self.after_write)

    def create_location(self):
        values = self.window.ask("محل جدید", [
            {"key": "kind", "label": "نوع محل", "type": "choice",
             "options": [(LOCATION_KIND_NAMES[key], key) for key in ("shelf", "section", "warehouse")]},
            {"key": "name", "label": "نام محل", "type": "text"},
            {"key": "description", "label": "توضیح", "type": "text"},
            {"key": "profile_ids", "label": "شرایط مجاز", "type": "checks",
             "options": [(profile["conditions"], profile["profile_id"])
                         for profile in self.profiles]}])
        if values is None:
            return
        self.window.call(lambda: self.client.call("locations.create", **values), self.after_write)

    def after_write(self, _result=None):
        self.load()


SALE_COLUMNS = [("دارو", "drug_name"), ("تعداد", lambda row: fa(row["quantity"])),
                ("نسخه", "prescription_no"), ("سری", "lot_number"),
                ("قیمت واحد", lambda row: money(row["unit_price"])),
                ("جمع", lambda row: money(row["quantity"] * row["unit_price"]))]


class SalePage(Page):
    title = "فروش و صدور فاکتور"
    auto_refresh = True

    def build(self):
        self.drugs = []
        self.by_id = {}
        self.basket = []
        self.quote_lines = None
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("جستجوی نام، کد یا بارکد")
        self.drug = QComboBox()
        self.drug.setMinimumWidth(240)
        self.qty = QSpinBox()
        self.qty.setRange(1, 999)
        self.batch = QComboBox()
        self.batch.setMinimumWidth(210)
        self.rx = QLineEdit()
        self.rx.setPlaceholderText("شماره نسخه")
        self.rx.setFixedWidth(150)
        row.addWidget(self.search, 2)
        row.addWidget(self.drug, 3)
        row.addWidget(QLabel("تعداد"))
        row.addWidget(self.qty)
        row.addWidget(self.batch, 2)
        row.addWidget(self.rx, 1)
        row.addWidget(self.button("افزودن", self.add_item, True))
        self.area.addLayout(row)
        self.batch_note = QLabel()
        self.batch_note.setObjectName("muted")
        self.area.addWidget(self.batch_note)
        self.table = make_table(SALE_COLUMNS)
        self.area.addWidget(self.table, 1)
        footer = QHBoxLayout()
        self.patient = QLineEdit()
        self.patient.setPlaceholderText("کد ملی بیمار (اختیاری)")
        footer.addWidget(self.patient, 2)
        footer.addWidget(self.button("حذف قلم", self.remove_item))
        footer.addWidget(self.button("خالی کردن سبد", self.clear_basket))
        footer.addStretch(1)
        self.total = QLabel("جمع: ۰ ریال")
        self.total.setObjectName("total")
        footer.addWidget(self.total)
        footer.addWidget(self.button("ثبت فروش", self.commit, True))
        self.area.addLayout(footer)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet(f"color: {COLORS['red']};")
        self.area.addWidget(self.note)
        self.search.textChanged.connect(lambda _: self.filter_drugs())
        self.drug.currentIndexChanged.connect(lambda _: self.load_batches())

    def load(self):
        def work():
            return self.client.call("drugs.list")

        def done(rows):
            self.drugs = [row for row in rows if row["active"] and row["price_set"]]
            self.by_id = {row["drug_id"]: row for row in self.drugs}
            self.filter_drugs()
            self.show_basket()

        self.window.call(work, done)

    def filter_drugs(self):
        query = self.search.text().strip()
        rows = [row for row in self.drugs if not query or query in row["brand_name"]
                or query in row["generic_name"] or query in row["drug_code"]
                or query in row["barcode"]]
        current = self.drug.currentData()
        fill_combo(self.drug, rows, lambda row: row["brand_name"], lambda row: row["drug_id"])
        index = self.drug.findData(current)
        self.drug.setCurrentIndex(index if index >= 0 else 0)
        self.load_batches()

    def load_batches(self):
        drug_id = self.drug.currentData()
        self.batch.clear()
        self.batch.addItem("خودکار (نزدیک‌ترین انقضا)", None)
        self.batch_note.setText("")
        if drug_id is None:
            return

        def done(data):
            if self.drug.currentData() != drug_id:
                return
            for item in data["batches"]:
                if item["sellable"]:
                    self.batch.addItem(
                        f"{item['lot_number']} — {item['shelf_name']} — "
                        f"{money(item['physical_qty'])} عدد — {item['expiry_date']}",
                        item["receipt_id"])
            alternatives = data["alternatives"]
            if alternatives:
                names = "، ".join(f"{item['brand_name']} ({fa(item['stock'])} عدد)"
                                  for item in alternatives)
                self.batch_note.setText(f"جایگزین‌های ثبت‌شده: {names}")

        self.window.call(lambda: self.client.call("drugs.detail", drug_id=drug_id), done)

    def add_item(self):
        drug_id = self.drug.currentData()
        if drug_id is None:
            return
        drug = self.by_id[drug_id]
        prescription = self.rx.text().strip() or None
        if drug["category"] != "OTC" and not prescription:
            QMessageBox.information(self, "نسخه", "برای داروی نسخه‌ای شماره نسخه لازم است.")
            return
        receipt = self.batch.currentData()
        lot = "FEFO"
        if receipt is not None:
            lot = self.batch.currentText().split(" — ")[0]
        for item in self.basket:
            if (item["drug_id"], item["receipt_id"], item["prescription_no"]) == (drug_id, receipt, prescription):
                item["quantity"] += self.qty.value()
                break
        else:
            self.basket.append({"drug_id": drug_id, "drug_name": drug["brand_name"],
                                "quantity": self.qty.value(), "receipt_id": receipt,
                                "lot_number": lot, "prescription_no": prescription,
                                "unit_price": drug["official_price"]})
        self.rx.clear()
        self.show_basket()

    def remove_item(self):
        index = self.table.currentRow()
        if 0 <= index < len(self.basket):
            self.basket.pop(index)
        self.show_basket()

    def clear_basket(self):
        self.basket = []
        self.patient.clear()
        self.show_basket()

    def items(self):
        return [{"drug_id": item["drug_id"], "quantity": item["quantity"],
                 "prescription_no": item["prescription_no"], "receipt_id": item["receipt_id"]}
                for item in self.basket]

    def show_basket(self):
        fill_table(self.table, self.basket, SALE_COLUMNS)
        total = sum(item["quantity"] * item["unit_price"] for item in self.basket)
        self.total.setText(f"جمع: {money(total)} ریال")
        if not self.basket:
            return

        def done(result):
            if result["ok"]:
                self.note.setText("")
            else:
                alternatives = result.get("alternatives") or []
                text = result["message"]
                if alternatives:
                    text += " | جایگزین: " + "، ".join(item["brand_name"] for item in alternatives)
                self.note.setText(text)

        def failed(message):
            self.note.setText(message)

        self.window.call(lambda: self.client.call("sales.quote", items=self.items()), done, failed)

    def commit(self):
        if not self.basket:
            return
        items = self.items()
        national = self.patient.text().strip() or None

        def done(invoice):
            self.basket = []
            self.patient.clear()
            self.show_basket()
            self.window.call(lambda: self.client.call("sales.detail",
                                                      invoice_no=invoice["invoice_no"]),
                             lambda detail: InvoiceDialog(self.window, detail, True).exec())

        def failed(message):
            self.note.setText(message)

        self.window.call(lambda: self.client.call("sales.commit", items=items,
                                                  national_id=national), done, failed)
INVOICE_COLUMNS = [("شماره", "invoice_no"), ("تاریخ", "issued_at"), ("صادرکننده", "issuer"),
                   ("کد ملی بیمار", lambda row: row["patient_national_id"] or "—"),
                   ("مبلغ", lambda row: money(row["total"]))]


class InvoicesPage(Page):
    title = "فاکتورها"

    def build(self):
        row = self.lane()
        row.addWidget(QLabel("برای مشاهدهٔ اقلام، فاکتور را انتخاب و باز کنید."))
        row.addStretch(1)
        row.addWidget(self.button("باز کردن", self.open_selected, True))
        self.table = make_table(INVOICE_COLUMNS)
        self.table.doubleClicked.connect(lambda _: self.open_selected())
        self.area.addWidget(self.table, 1)

    def load(self):
        self.window.call(lambda: self.client.call("sales.invoices"), self.show_data)

    def show_data(self, rows):
        self.rows = rows
        fill_table(self.table, rows, INVOICE_COLUMNS)

    def open_selected(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        can_return = self.role in ("pharmacist", "manager")
        self.window.call(lambda: self.client.call("sales.detail",
                                                  invoice_no=record["invoice_no"]),
                         lambda detail: InvoiceDialog(self.window, detail, can_return,
                                                      self.role).exec())


class InvoiceDialog(QDialog):
    columns = [("دارو", "brand_name"), ("تعداد", lambda row: fa(row["quantity"])),
               ("قیمت واحد", lambda row: money(row["unit_sale_price"])),
               ("جمع", lambda row: money(row["quantity"] * row["unit_sale_price"])),
               ("سری", "lot_number"), ("انقضا", "expiry_date"),
               ("قفسه", "shelf_name"),
               ("نسخه", lambda row: row["prescription_no"] or "—"),
               ("انتخاب", lambda row: "دستی" if row["selection_mode"] == "manual" else "خودکار"),
               ("قابل مرجوعی", lambda row: fa(row["returnable"]))]
    patient_columns = columns[:4]

    def __init__(self, window, detail, can_return, role=None):
        super().__init__(window)
        self.window = window
        self.detail = detail
        self.lines = detail["lines"]
        if role == "patient":
            self.columns = self.patient_columns
        self.setWindowTitle(f"فاکتور {detail['header']['invoice_no']}")
        self.resize(980, 620)
        outer = QVBoxLayout(self)
        header = detail["header"]
        title = QLabel(f"فاکتور {header['invoice_no']}")
        title.setObjectName("subhead")
        outer.addWidget(title)
        info = QLabel(f"{header['issued_at']} — صادرکننده: {header['issuer']} — "
                      f"بیمار: {header['patient_national_id'] or '—'} — "
                      f"جمع: {money(detail['total'])} ریال")
        info.setObjectName("muted")
        outer.addWidget(info)
        self.table = make_table(self.columns)
        fill_table(self.table, self.lines, self.columns)
        if self.lines:
            self.table.selectRow(0)
        outer.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.button("چاپ", lambda: print_invoice(self, self.detail)))
        close = QPushButton("بستن")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        outer.addLayout(buttons)
        if can_return and any(line["returnable"] for line in self.lines):
            frame = QFrame()
            frame.setObjectName("card")
            frame.setAttribute(Qt.WA_StyledBackground, True)
            box = QHBoxLayout(frame)
            self.return_qty = QSpinBox()
            self.return_qty.setRange(1, 1)
            self.condition = QComboBox()
            self.condition.addItem("سالم", "sound")
            self.condition.addItem("آسیب‌دیده", "damaged")
            self.reason = QLineEdit()
            self.reason.setPlaceholderText("دلیل مرجوعی")
            box.addWidget(QLabel("مرجوعی قلم انتخابی:"))
            box.addWidget(QLabel("تعداد"))
            box.addWidget(self.return_qty)
            box.addWidget(self.condition)
            box.addWidget(self.reason, 1)
            box.addWidget(self.button("ثبت مرجوعی", self.create_return, True))
            outer.addWidget(frame)
            self.table.itemSelectionChanged.connect(self.line_changed)
            self.line_changed()

    def button(self, text, slot, primary=False):
        button = QPushButton(text)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(lambda checked=False, target=slot: target())
        return button

    def line_changed(self):
        record = selected_row(self.table, self.lines)
        self.return_qty.setMaximum(max(1, record["returnable"] if record else 1))
        self.return_qty.setEnabled(bool(record and record["returnable"]))

    def create_return(self):
        record = selected_row(self.table, self.lines)
        if not record:
            return
        payload = {"line_id": record["line_id"], "quantity": self.return_qty.value(),
                   "item_condition": self.condition.currentData(),
                   "reason": self.reason.text().strip()}

        def done(result):
            label = OUTCOME_NAMES.get(result["outcome"], result["outcome"])
            QMessageBox.information(self, "مرجوعی", f"مرجوعی ثبت شد: {label}")
            self.accept()

        self.window.call(lambda: self.client.call("returns.create", **payload), done)


WASTE_COLUMNS = [("دارو", "brand_name"), ("سری", "lot_number"),
                 ("تعداد", lambda row: fa(row["quantity"])), ("دلیل", "reason"),
                 ("وضعیت", lambda row: WASTE_NAMES.get(row["status"], row["status"])),
                 ("درخواست‌کننده", "submitted_name"),
                 ("تأییدکننده", lambda row: row["finalized_name"] or "—"),
                 ("تاریخ", "recorded_at")]


class WastePage(Page):
    title = "ضایعات"

    def build(self):
        row = self.lane()
        row.addStretch(1)
        if self.role == "manager":
            row.addWidget(self.button("تأیید ضایعات", self.finalize, True))
        row.addWidget(self.button("به‌روزرسانی", lambda: self.load()))
        self.table = make_table(WASTE_COLUMNS)
        self.area.addWidget(self.table, 1)

    def load(self):
        self.window.call(lambda: self.client.call("waste.list"), self.show_data)

    def show_data(self, rows):
        self.rows = rows
        fill_table(self.table, rows, WASTE_COLUMNS)

    def finalize(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        if record["status"] != "pending":
            QMessageBox.information(self, "ضایعات", "این درخواست قبلاً تأیید شده است.")
            return
        if QMessageBox.question(self, "تأیید", f"ضایعات {record['brand_name']} تأیید شود؟") != QMessageBox.Yes:
            return
        self.window.call(lambda: self.client.call("waste.finalize", waste_id=record["waste_id"]),
                         lambda _result: self.load())


class ReportsPage(Page):
    title = "گزارش‌ها"
    specs = [
        ("stock", "reports.stock", "موجودی", {"warehouseKeeper"},
         [("دارو", "brand_name"), ("سری", "lot_number"), ("قفسه", "shelf_name"),
          ("انقضا", "expiry_date"), ("موجودی", "physical_qty"),
          ("خرید", lambda row: money(row["purchase_price"]))], False),
        ("expiring", "reports.expiring", "نزدیک انقضا", {"warehouseKeeper"},
         [("دارو", "brand_name"), ("سری", "lot_number"), ("قفسه", "shelf_name"),
          ("انقضا", "expiry_date"), ("موجودی", "physical_qty"),
          ("روز مانده", lambda row: fa(row["days_left"]))], False),
        ("intake", "reports.intake", "ورود کالا", {"warehouseKeeper"},
         [("تاریخ", "received_at"), ("دارو", "brand_name"), ("سری", "lot_number"),
          ("تعداد", lambda row: fa(row["received_qty"])),
          ("قیمت خرید", lambda row: money(row["purchase_price"])),
          ("تأمین‌کننده", "supplier_name"), ("ثبت‌کننده", "receiver")], True),
        ("sales", "reports.sales", "فروش", {"pharmacist"},
         [("فاکتور", "invoice_no"), ("تاریخ", "issued_at"), ("دارو", "brand_name"),
          ("تعداد", lambda row: fa(row["quantity"])),
          ("قیمت", lambda row: money(row["unit_sale_price"])),
          ("جمع", lambda row: money(row["subtotal"])), ("داروساز", "issuer")], True),
        ("returns", "reports.returns", "مرجوعی", {"pharmacist"},
         [("تاریخ", "recorded_at"), ("دارو", "brand_name"), ("سری", "lot_number"),
          ("تعداد", lambda row: fa(row["quantity"])),
          ("وضعیت", lambda row: CONDITION_NAMES.get(row["item_condition"], row["item_condition"])),
          ("نتیجه", lambda row: OUTCOME_NAMES.get(row["outcome"], row["outcome"])),
          ("دلیل", "reason"), ("ثبت‌کننده", "recorder")], True),
        ("waste", "reports.waste", "ضایعات", {"pharmacist"},
         [("تاریخ", "recorded_at"), ("دارو", "brand_name"), ("سری", "lot_number"),
          ("تعداد", lambda row: fa(row["quantity"])), ("دلیل", "reason"),
          ("وضعیت", lambda row: WASTE_NAMES.get(row["status"], row["status"])),
          ("درخواست‌کننده", "submitter"),
          ("تأییدکننده", lambda row: row["finalizer"] or "—")], True),
    ]

    def build(self):
        filters = self.lane()
        filters.addWidget(QLabel("از"))
        self.start = QDateEdit()
        self.start.setCalendarPopup(True)
        self.start.setDisplayFormat("yyyy-MM-dd")
        self.start.setLayoutDirection(Qt.LeftToRight)
        self.start.setDate(QDate.currentDate().addDays(-30))
        filters.addWidget(self.start)
        filters.addWidget(QLabel("تا"))
        self.end = QDateEdit()
        self.end.setCalendarPopup(True)
        self.end.setDisplayFormat("yyyy-MM-dd")
        self.end.setLayoutDirection(Qt.LeftToRight)
        self.end.setDate(QDate.currentDate())
        filters.addWidget(self.end)
        filters.addWidget(QLabel("بازهٔ انقضا (روز)"))
        self.days = QSpinBox()
        self.days.setRange(1, 365)
        self.days.setValue(60)
        filters.addWidget(self.days)
        filters.addWidget(self.button("اعمال", lambda: self.load(), True))
        filters.addStretch(1)
        self.tabs = QTabWidget()
        self.area.addWidget(self.tabs, 1)
        self.tables = {}
        for key, _cmd, label, roles, columns, dated in self.specs:
            if self.role != "manager" and self.role not in roles:
                continue
            table = make_table(columns)
            self.tables[key] = (table, columns)
            self.tabs.addTab(table, label)

    def load(self):
        date_from = self.start.date().toString("yyyy-MM-dd")
        date_to = self.end.date().toString("yyyy-MM-dd")
        calls = []
        for key, cmd, _label, roles, _columns, dated in self.specs:
            if key not in self.tables:
                continue
            params = {}
            if dated:
                params = {"date_from": date_from, "date_to": date_to}
            elif key == "expiring":
                params = {"days": self.days.value()}
            calls.append((key, cmd, params))

        def work():
            return {key: self.client.call(cmd, **params) for key, cmd, params in calls}

        self.window.call(work, self.show_data)

    def show_data(self, data):
        for key, rows in data.items():
            table, columns = self.tables[key]
            fill_table(table, rows, columns)
            if key == "expiring":
                tint_expiry(table, rows, 3)
class NoticeDialog(QDialog):
    def __init__(self, window, detail):
        super().__init__(window)
        self.window = window
        self.setWindowTitle("پیام داخلی")
        self.resize(640, 560)
        outer = QVBoxLayout(self)
        body = QLabel(detail["notice"]["body"])
        body.setWordWrap(True)
        body.setObjectName("subhead")
        outer.addWidget(body)
        meta = QLabel("گیرندگان: " + "، ".join(row["full_name"] for row in detail["recipients"]))
        meta.setObjectName("muted")
        meta.setWordWrap(True)
        outer.addWidget(meta)
        outer.addWidget(QLabel("پاسخ‌ها"))
        replies = make_table([("نویسنده", "author"), ("متن", "body"), ("زمان", "sent_at")])
        fill_table(replies, detail["replies"], [("", "author"), ("", "body"), ("", "sent_at")])
        outer.addWidget(replies, 1)
        outer.addWidget(QLabel("گزارش‌های کار"))
        reports = make_table([("نویسنده", "author"), ("متن", "body"),
                              ("زمان", "submitted_at")])
        fill_table(reports, detail["reports"],
                   [("", "author"), ("", "body"), ("", "submitted_at")])
        outer.addWidget(reports, 1)
        self.body = QTextEdit()
        self.body.setFixedHeight(70)
        self.body.setPlaceholderText("متن پاسخ یا گزارش کار")
        outer.addWidget(self.body)
        row = QHBoxLayout()
        row.addStretch(1)
        if window.user["user_id"] in {item["user_id"] for item in detail["recipients"]}:
            row.addWidget(self.button("ارسال پاسخ", self.reply))
            row.addWidget(self.button("ثبت گزارش کار", self.report))
        close = QPushButton("بستن")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        outer.addLayout(row)
        self.notice_id = detail["notice"]["notice_id"]

    def button(self, text, slot):
        button = QPushButton(text)
        button.clicked.connect(lambda checked=False, target=slot: target())
        return button

    def reply(self):
        text = self.body.toPlainText().strip()
        if not text:
            return
        self.window.call(lambda: self.client.call("notices.reply", notice_id=self.notice_id,
                                                  body=text), lambda _result: self.accept())

    def report(self):
        text = self.body.toPlainText().strip()
        if not text:
            return
        self.window.call(lambda: self.client.call("work.reports.submit",
                                                  notice_id=self.notice_id, body=text),
                         lambda _result: self.accept())


class MessagesPage(Page):
    title = "پیام‌ها"

    def build(self):
        row = self.lane()
        row.addStretch(1)
        if self.role == "manager":
            row.addWidget(self.button("پیام جدید", self.compose, True))
        row.addWidget(self.button("باز کردن", self.open_selected))
        self.tabs = QTabWidget()
        self.inbox = make_table([("فرستنده", "sender_name"), ("متن", "body"),
                                 ("زمان", "sent_at"), ("پاسخ", "replied"), ("گزارش", "reported")])
        self.inbox.doubleClicked.connect(lambda _: self.open_selected())
        self.tabs.addTab(self.inbox, "صندوق ورودی")
        self.sent = None
        if self.role == "manager":
            self.sent = make_table([("متن", "body"), ("زمان", "sent_at"),
                                    ("گیرندگان", "recipients"), ("پاسخ", "replies"),
                                    ("گزارش", "reports")])
            self.tabs.addTab(self.sent, "ارسال‌شده")
        self.area.addWidget(self.tabs, 1)
        self.inbox_rows = []
        self.sent_rows = []
        self.staff = []

    def load(self):
        def work():
            data = {"inbox": self.client.call("notices.inbox")}
            if self.role == "manager":
                data["sent"] = self.client.call("notices.sent")
                data["staff"] = self.client.call("users.list")
            return data

        self.window.call(work, self.show_data)

    def show_data(self, data):
        self.inbox_rows = data["inbox"]
        fill_table(self.inbox, self.inbox_rows,
                   [("", "sender_name"), ("", "body"), ("", "sent_at"),
                    ("", "replied"), ("", "reported")])
        if self.sent is not None:
            self.sent_rows = data["sent"]
            self.staff = data["staff"]
            fill_table(self.sent, self.sent_rows,
                       [("", "body"), ("", "sent_at"), ("", "recipients"),
                        ("", "replies"), ("", "reports")])

    def open_selected(self):
        if self.tabs.currentIndex() == 0:
            record = selected_row(self.inbox, self.inbox_rows)
        else:
            record = selected_row(self.sent, self.sent_rows) if self.sent else None
        if not record:
            return
        self.window.call(lambda: self.client.call("notices.detail",
                                                  notice_id=record["notice_id"]),
                         lambda detail: (NoticeDialog(self.window, detail).exec(), self.load()))

    def compose(self):
        staff = self.staff or []
        values = self.window.ask("پیام داخلی جدید", [
            {"key": "user_ids", "label": "گیرندگان", "type": "checks",
             "options": [(row["full_name"], row["user_id"]) for row in staff]},
            {"key": "body", "label": "متن پیام", "type": "multiline"}])
        if values is None:
            return
        self.window.call(lambda: self.client.call("notices.send", **values), lambda _r: self.load())


class UsersPage(Page):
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
        options = [(ROLE_NAMES[key], key) for key in ("manager", "pharmacist", "warehouseKeeper")]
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
        options = [(ROLE_NAMES[key], key) for key in ("manager", "pharmacist", "warehouseKeeper")]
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


NAV = {"dashboard": "داشبورد", "catalog": "داروها", "sale": "فروش", "stock": "انبار",
       "invoices": "فاکتورها", "waste": "ضایعات", "reports": "گزارش‌ها",
       "messages": "پیام‌ها", "users": "کاربران", "audit": "رویدادها", "backup": "پشتیبان"}
ICON_NAMES = {"dashboard", "catalog", "sale", "invoices", "audit"}


class _Emitter(QObject):
    signal = Signal(int, object, object)


class MainWindow(QMainWindow):
    def __init__(self, client):
        super().__init__()
        self.client = client
        self.user = None
        self.shell = None
        self.rev = None
        self.polling = False
        self.jobs = {}
        self.job_ids = itertools.count(1)
        self.emitter = _Emitter()
        self.emitter.signal.connect(self._finished)
        self.default_address = client.base_url.replace("http://", "").replace("https://", "")
        self.setWindowTitle("قانون — سامانهٔ داروخانه")
        self.resize(1360, 860)
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.login = LoginPage(self)
        self.stack.addWidget(self.login)
        self.timer = QTimer(self)
        self.timer.setInterval(5000)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.statusBar().showMessage("برای ورود، نشانی سرور و اطلاعات حساب را وارد کنید.")

    def run(self, work, done):
        job = next(self.job_ids)
        self.jobs[job] = done

        def target():
            try:
                result, error = work(), None
            except Exception as exc:
                result, error = None, exc
            self.emitter.signal.emit(job, result, error)

        threading.Thread(target=target, daemon=True).start()

    @Slot(int, object, object)
    def _finished(self, job, result, error):
        callback = self.jobs.pop(job, None)
        if callback is not None:
            callback(result, error)

    def call(self, work, done=None, failed=None):
        def finished(result, error):
            if error is not None:
                message = str(error) if isinstance(error, QanunError) else f"خطای غیرمنتظره: {error}"
                if failed is not None:
                    failed(message)
                else:
                    QMessageBox.warning(self, "انجام نشد", message)
                return
            self.rev = self.client.revision
            if done is not None:
                done(result)

        self.run(work, finished)

    def ask(self, title, fields, data=None):
        dialog = Form(self, title, fields, data)
        return dialog.values() if dialog.exec() == QDialog.Accepted else None

    def attach(self, user):
        self.user = user
        self.rev = self.client.revision
        self.build_shell()
        self.stack.setCurrentWidget(self.shell)
        self.statusBar().showMessage(
            f"{user['full_name']} — {ROLE_NAMES.get(user['role'], user['role'])}")

    def build_shell(self):
        if self.shell is not None:
            self.stack.removeWidget(self.shell)
            self.shell.deleteLater()
        shell = QWidget()
        shell.setObjectName("canvas")
        layout = QVBoxLayout(shell)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        mast = QFrame()
        mast.setObjectName("mast")
        mast_row = QHBoxLayout(mast)
        mast_row.setContentsMargins(22, 10, 22, 10)
        brand = QLabel("قانون")
        brand.setObjectName("wordmark")
        who = QLabel(f"{self.user['full_name']} · {ROLE_NAMES.get(self.user['role'], '')}")
        who.setObjectName("brandDetail")
        signout = QPushButton("خروج")
        signout.setObjectName("signout")
        signout.clicked.connect(lambda: self.logout())
        mast_row.addWidget(brand)
        mast_row.addSpacing(14)
        mast_row.addWidget(who)
        mast_row.addStretch(1)
        mast_row.addWidget(signout)
        layout.addWidget(mast)
        tabs = QFrame()
        tabs.setObjectName("tabs")
        tab_row = QHBoxLayout(tabs)
        tab_row.setContentsMargins(14, 6, 14, 6)
        tab_row.setSpacing(6)
        self.nav = QButtonGroup(self)
        self.nav.setExclusive(True)
        pages = QStackedWidget()
        role = self.user["role"]
        entries = []
        if role == "patient":
            entries = [("invoices", InvoicesPage)]
        else:
            entries.append(("dashboard", DashboardPage))
            entries.append(("catalog", CatalogPage))
            if role in ("pharmacist", "manager"):
                entries.append(("sale", SalePage))
            entries.append(("stock", StockPage))
            entries.append(("invoices", InvoicesPage))
            if role in ("pharmacist", "manager"):
                entries.append(("waste", WastePage))
            entries.append(("reports", ReportsPage))
            entries.append(("messages", MessagesPage))
            if role == "manager":
                entries += [("users", UsersPage), ("audit", AuditPage), ("backup", BackupPage)]
        first = None
        for key, page_class in entries:
            page = page_class(self)
            button = QPushButton(NAV[key])
            button.setObjectName("nav")
            button.setCheckable(True)
            if key in ICON_NAMES:
                button.setIcon(nav_icon(key))
            button.clicked.connect(lambda checked=False, target=page: self.show_page(target))
            self.nav.addButton(button)
            tab_row.addWidget(button)
            pages.addWidget(page)
            first = first or (button, page)
        tab_row.addStretch(1)
        layout.addWidget(tabs)
        layout.addWidget(pages, 1)
        self.pages = pages
        self.stack.addWidget(shell)
        self.shell = shell
        if first:
            first[0].setChecked(True)
            self.show_page(first[1])

    def show_page(self, page):
        self.pages.setCurrentWidget(page)
        page.load()

    def poll(self):
        if not self.client.token or self.polling or self.user is None:
            return
        self.polling = True

        def done(rev, _error):
            self.polling = False
            if rev is None:
                self.statusBar().showMessage("ارتباط با سرور برقرار نیست.")
                return
            self.statusBar().showMessage(
                f"{self.user['full_name']} — متصل به {self.client.base_url}")
            if self.rev is not None and rev != self.rev:
                self.rev = rev
                page = self.pages.currentWidget()
                if getattr(page, "auto_refresh", False):
                    page.load()

        self.run(self.client.server_revision, done)

    def logout(self):
        def done(_result=None, _error=None):
            self.client.token = None
            self.user = None
            self.rev = None
            if self.shell is not None:
                self.stack.removeWidget(self.shell)
                self.shell.deleteLater()
                self.shell = None
            self.login.reset()
            self.stack.setCurrentWidget(self.login)
            self.statusBar().showMessage("از سامانه خارج شدید.")

        self.run(lambda: self.client.logout(), done)
