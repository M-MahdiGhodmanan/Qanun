"""Shared Qt widgets, Persian formatting helpers, and domain display labels.

This module is the bottom layer of the UI package: page modules and dialogs
reuse these helpers instead of duplicating table setup or number formatting.
"""

from __future__ import annotations

from PySide6.QtCore import QDate, Qt
from html import escape

from PySide6.QtGui import QColor, QRegularExpressionValidator, QTextDocument
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDateEdit, QDialog,
    QDialogButtonBox, QFormLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QTextEdit,
    QVBoxLayout, QWidget,
)

from ui_theme import COLORS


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
    "waste_final": "تأیید ضایعات", "waste_create": "ضایعات مستقیم",
    "price_change": "تغییر قیمت", "drug_create": "ثبت دارو", "drug_update": "ویرایش دارو",
    "drug_archive": "غیرفعال‌سازی دارو", "substitution_set": "تعریف جایگزین",
    "substitution_remove": "حذف جایگزین", "user_create": "ایجاد کاربر",
    "user_update": "ویرایش کاربر", "user_delete": "حذف کاربر",
    "user_deactivate": "غیرفعال‌سازی کاربر", "user_reactivate": "فعال‌سازی کاربر", "location_create": "ثبت محل", "batch_move": "جابه‌جایی سری",
    "notice_send": "ارسال پیام", "notice_reply": "پاسخ پیام", "work_report": "گزارش کار",
    "patient_login": "ورود بیمار", "backup_import": "بازیابی پشتیبان",
    "backup_export": "تهیهٔ پشتیبان",
    "admin_setup": "ساخت حساب مدیر",
    "admin_login": "ورود مدیر",
    "admin_migration": "مهاجرت مدیران قدیمی",
}


LOGIN_TAB_STAFF = 0
LOGIN_TAB_PATIENT = 1
LOGIN_TAB_ADMIN = 2


LAST_SERVER_URL_KEY = "last_server_url"
LAST_SERVER_ID_KEY = "last_server_id"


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


def save_last_server(settings, url, server_id):
    """Remember only the selected server URL and stable identity."""
    if settings is None:
        return
    settings.setValue(LAST_SERVER_URL_KEY, str(url or ""))
    settings.setValue(LAST_SERVER_ID_KEY, str(server_id or ""))
    sync = getattr(settings, "sync", None)
    if callable(sync):
        sync()


def load_last_server(settings):
    """Return ``(last_server_url, last_server_id)`` from settings."""
    if settings is None:
        return "", ""
    url = settings.value(LAST_SERVER_URL_KEY, "") or ""
    server_id = settings.value(LAST_SERVER_ID_KEY, "") or ""
    return str(url), str(server_id)


def format_server(server):
    """Format one discovered server for the login selector."""
    if not isinstance(server, dict):
        return str(server)
    name = server.get("display_name") or server.get("name") or "سرور قانون"
    address = server.get("address")
    if not address:
        host = server.get("host") or ""
        port = server.get("port") or server.get("tcp_port") or 8765
        address = f"{host}:{port}" if host else str(server.get("url") or "")
    label = server.get("db_label") or ""
    parts = [str(name)]
    if address:
        parts.append(str(address))
    if label:
        parts.append(str(label))
    return " — ".join(parts)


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
        f"<tr><td>{escape(str(line['brand_name']))}</td><td>{fa(line['quantity'])}</td>"
        f"<td>{money(line['unit_sale_price'])}</td>"
        f"<td>{money(line['quantity'] * line['unit_sale_price'])}</td></tr>"
        for line in lines)
    html = (
        "<html dir='rtl'><body style=\"font-family:'Vazirmatn';\">"
        "<h2>داروخانهٔ قانون</h2>"
        f"<p>فاکتور {escape(str(header['invoice_no']))} — {escape(str(header['issued_at']))}</p>"
        f"<p>صادرکننده: {escape(str(header['issuer']))} — کد ملی بیمار: "
        f"{escape(str(header.get('patient_national_id') or '—'))}</p>"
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
    """Base page with a title and lazy load hook; subclasses build controls in build()."""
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
