"""Login and role-aware landing dashboard pages."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QTabWidget, QVBoxLayout, QWidget,
)

from client import Client
from service import QanunError
from ui_theme import ASSETS, COLORS

from .common import Page, base_url, fa, fill_table, make_table, tint_expiry


class LoginPage(QWidget):
    """Staff and patient login screen; remembers only the server address, never passwords."""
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
        # Rebuild the client so a failed or previous session never reuses its
        # token when connecting to a different server address.
        self.window.client = Client(base)
        self.error.setText("")
        self.enter.setEnabled(False)
        self.enter.setText("در حال اتصال…")
        if self.tabs.currentIndex() == 0:
            work = lambda: self.window.client.login(self.username.text().strip(),
                                                    self.password.text())
        else:
            # Patients sign in by national ID only; the server scopes the
            # resulting session to that patient's own invoices.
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
    """Role-aware overview of stock health, expiry risk, and low-stock alerts."""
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
