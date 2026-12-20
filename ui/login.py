"""Login and role-aware landing dashboard pages."""

from __future__ import annotations

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QTabWidget, QVBoxLayout, QWidget,
)

from client import Client
from discovery import discover_servers
from service import QanunError
from ui_theme import ASSETS, COLORS

from .common import (
    Page, base_url, fa, fill_table, format_server, load_last_server,
    make_table, save_last_server, tint_expiry,
)


class LoginPage(QWidget):
    """Staff and patient login screen with automatic LAN server discovery.

    Passwords and national IDs are never persisted; only the selected server
    URL and its stable identity are remembered in ``QSettings``.
    """

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.servers = []
        self._discovering = False
        self.auto_discover = bool(getattr(window, "auto_discover", False))
        self.setObjectName("canvas")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        form_column = QVBoxLayout()
        form_column.setContentsMargins(40, 40, 40, 40)
        card = QFrame()
        card.setObjectName("loginForm")
        card.setAttribute(Qt.WA_StyledBackground, True)
        card.setMaximumWidth(470)
        box = QVBoxLayout(card)
        box.setContentsMargins(26, 24, 26, 24)
        box.setSpacing(10)
        title = QLabel("قانون")
        title.setObjectName("title")
        subtitle = QLabel("سامانهٔ یکپارچهٔ داروخانه")
        subtitle.setObjectName("muted")
        box.addWidget(title)
        box.addWidget(subtitle)

        self.server_combo = None
        self.refresh_button = None
        self.manual_toggle = None
        self.discovery_status = None
        if self.auto_discover:
            box.addWidget(QLabel("سرور روی شبکهٔ محلی"))
            server_row = QHBoxLayout()
            self.server_combo = QComboBox()
            self.server_combo.setMinimumWidth(240)
            self.server_combo.currentIndexChanged.connect(self._server_changed)
            server_row.addWidget(self.server_combo, 1)
            self.refresh_button = QPushButton("جستجوی مجدد")
            self.refresh_button.clicked.connect(self.refresh_servers)
            server_row.addWidget(self.refresh_button)
            box.addLayout(server_row)
            self.discovery_status = QLabel("در حال جستجوی سرور روی شبکهٔ محلی…")
            self.discovery_status.setObjectName("muted")
            self.discovery_status.setWordWrap(True)
            box.addWidget(self.discovery_status)
            self.manual_toggle = QPushButton("نشانی دستی")
            self.manual_toggle.setCheckable(True)
            self.manual_toggle.toggled.connect(self._toggle_manual)
            box.addWidget(self.manual_toggle)
        else:
            box.addWidget(QLabel("اتصال مستقیم"))

        self.manual_box = QWidget()
        manual_layout = QVBoxLayout(self.manual_box)
        manual_layout.setContentsMargins(0, 0, 0, 0)
        manual_layout.setSpacing(6)
        manual_layout.addWidget(QLabel("نشانی سرور"))
        self.address = QLineEdit(getattr(window, "default_address", ""))
        manual_layout.addWidget(self.address)
        manual_hint = QLabel("نمونه: 192.168.1.10:8765")
        manual_hint.setObjectName("muted")
        manual_hint.setWordWrap(True)
        manual_layout.addWidget(manual_hint)
        box.addWidget(self.manual_box)
        self.manual_box.setVisible(not self.auto_discover)

        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet(f"color: {COLORS['amber']};")
        self.notice.hide()
        box.addWidget(self.notice)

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
        if self.auto_discover:
            QTimer.singleShot(0, self.refresh_servers)

    def _toggle_manual(self, checked):
        # Manual entry is an escape hatch for routed networks or diagnostics.
        # When opened, prefill it with the currently selected server address.
        if checked and not self.address.text().strip():
            server = self.current_server()
            if server:
                self.address.setText(str(server.get("address") or server.get("url") or ""))
        self.manual_box.setVisible(bool(checked))

    def _server_changed(self, _index):
        if self.auto_discover and self.discovery_status is not None:
            server = self.current_server()
            if server:
                self.discovery_status.setText(
                    f"سرور انتخاب‌شده: {format_server(server)}")

    def current_server(self):
        if self.server_combo is None:
            return None
        data = self.server_combo.currentData()
        return data if isinstance(data, dict) else None

    def selected_base_url(self):
        """Resolve the URL to use: selected discovery result or manual address."""
        if self.server_combo is not None and self.manual_box.isHidden():
            server = self.current_server()
            if server and server.get("url"):
                return base_url(str(server["url"]))
            raise ValueError
        return base_url(self.address.text())

    def refresh_servers(self):
        if not self.auto_discover or self._discovering:
            return
        self._discovering = True
        if self.refresh_button is not None:
            self.refresh_button.setEnabled(False)
        if self.discovery_status is not None:
            self.discovery_status.setText("در حال جستجوی سرور روی شبکهٔ محلی…")
        self.error.setText("")
        last_url, last_id = load_last_server(QSettings())

        def work():
            # UDP broadcast and fallback probing can block; keep them off the
            # GUI thread and return only confirmed server metadata.
            return discover_servers(
                last_server_url=last_url or None,
                last_server_id=last_id or None,
            )

        def done(servers, error):
            self._discovering = False
            if self.refresh_button is not None:
                self.refresh_button.setEnabled(True)
            if error is not None:
                self.apply_servers([])
                if self.discovery_status is not None:
                    self.discovery_status.setText(
                        "جستجوی خودکار سرور ممکن نشد؛ نشانی دستی را وارد کنید.")
                return
            self.apply_servers(servers or [], preferred_id=last_id)

        self.window.run(work, done)

    def apply_servers(self, servers, preferred_id=""):
        self.servers = list(servers)
        if self.server_combo is None:
            return
        self.server_combo.blockSignals(True)
        self.server_combo.clear()
        for server in self.servers:
            self.server_combo.addItem(format_server(server), server)
        # Prefer the remembered server when it is still present; otherwise
        # preselect the first result so a single-server LAN needs one click.
        selected = 0
        if preferred_id:
            for index in range(self.server_combo.count()):
                data = self.server_combo.itemData(index)
                if isinstance(data, dict) and data.get("server_id") == preferred_id:
                    selected = index
                    break
        if self.servers:
            self.server_combo.setCurrentIndex(selected)
        self.server_combo.blockSignals(False)
        if self.servers:
            count = fa(len(self.servers))
            if len(self.servers) == 1:
                message = f"{count} سرور پیدا شد و انتخاب شد."
            else:
                message = f"{count} سرور پیدا شد؛ سرور مورد نظر را انتخاب کنید."
            self.discovery_status.setText(message)
            if self.manual_toggle is not None and not self.manual_toggle.isChecked():
                self.manual_box.setVisible(False)
        else:
            self.discovery_status.setText(
                "سروری در شبکهٔ محلی پیدا نشد. سیستم مدیر باید روشن و متصل به شبکه باشد "
                "و فایروال اجازهٔ دسترسی بدهد؛ «جستجوی مجدد» را بزنید یا نشانی دستی را وارد کنید.")
            if self.manual_toggle is not None:
                self.manual_toggle.setChecked(True)
            else:
                self.manual_box.setVisible(True)

    def show_notice(self, text):
        if text:
            self.notice.setText(str(text))
            self.notice.show()
        else:
            self.notice.clear()
            self.notice.hide()

    def submit(self):
        try:
            base = self.selected_base_url()
        except ValueError:
            self.error.setText("سرور را انتخاب کنید یا نشانی دستی معتبر وارد کنید.")
            return
        # Rebuild the client so a failed or previous session never reuses its
        # token when connecting to a different server address.
        self.window.client = Client(base)
        self.error.setText("")
        self.enter.setEnabled(False)
        self.enter.setText("در حال اتصال…")
        is_staff = self.tabs.currentIndex() == 0
        username = self.username.text().strip()
        password = self.password.text()
        national_id = self.national_id.text().strip()
        client = self.window.client

        def work():
            # Confirm the selected endpoint and authenticate in the same worker.
            # The server returns the authoritative role; the client never picks it.
            health = client.health(timeout=5)
            if is_staff:
                user = client.login(username, password)
            else:
                # Patients sign in by national ID only; the server scopes the
                # resulting session to that patient's own invoices.
                user = client.patient_login(national_id)
            return user, health

        def done(result, error):
            self.enter.setEnabled(True)
            self.enter.setText("ورود")
            if error is not None:
                self.error.setText(str(error) if isinstance(error, QanunError) else f"خطا: {error}")
                return
            user, health = result
            try:
                # Persisting a convenience preference must never turn a
                # successful login into a failure.
                save_last_server(QSettings(), base, health.get("server_id", ""))
            except Exception:
                pass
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
