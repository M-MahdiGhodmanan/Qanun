"""Login and role-aware landing dashboard pages."""

from __future__ import annotations

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

from client import Client
from discovery import discover_servers
from service import QanunError
from ui_theme import ASSETS, COLORS

from .common import (
    LOGIN_TAB_ADMIN, LOGIN_TAB_PATIENT, LOGIN_TAB_STAFF, Page, base_url, fa,
    fill_table, format_server, load_last_server, make_table, save_last_server,
    tint_expiry,
)


class LoginPage(QWidget):
    """Three-tab login screen: staff, patients, and local-only manager.

    The startup admin-state check is supplied by ``MainWindow`` and is always
    read-only. The manager setup form is never shown as a global first-run
    wizard; it becomes visible only after the user explicitly opens the
    ``مدیر`` tab and the state says that no local manager exists.
    """

    # ``admin_stack`` page indexes. Keeping them named makes the state
    # transitions in ``_apply_admin_state`` easier to read and test.
    ADMIN_PAGE_SETUP = 0
    ADMIN_PAGE_LOGIN = 1
    ADMIN_PAGE_DISABLED = 2
    ADMIN_PAGE_ISSUE = 3

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.servers = []
        self._discovering = False
        self.auto_discover = bool(getattr(window, "auto_discover", False))
        self.admin_enabled = bool(getattr(window, "admin_enabled", True))
        self.setObjectName("canvas")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        form_column = QVBoxLayout()
        form_column.setContentsMargins(40, 40, 40, 40)
        card = QFrame()
        card.setObjectName("loginForm")
        card.setAttribute(Qt.WA_StyledBackground, True)
        card.setMaximumWidth(500)
        box = QVBoxLayout(card)
        box.setContentsMargins(26, 24, 26, 24)
        box.setSpacing(10)
        title = QLabel("قانون")
        title.setObjectName("title")
        subtitle = QLabel("سامانهٔ یکپارچهٔ داروخانه")
        subtitle.setObjectName("muted")
        box.addWidget(title)
        box.addWidget(subtitle)

        # Server discovery belongs to the LAN tabs only. The admin tab uses
        # the local host controller and never touches this selector.
        self.server_panel = self._build_server_panel()
        box.addWidget(self.server_panel)

        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setStyleSheet(f"color: {COLORS['amber']};")
        self.notice.hide()
        box.addWidget(self.notice)

        self.tabs = QTabWidget()
        self.staff_tab = self._build_staff_tab()
        self.patient_tab = self._build_patient_tab()
        self.admin_tab = self._build_admin_tab()
        self.tabs.addTab(self.staff_tab, "کارمندان")
        self.tabs.addTab(self.patient_tab, "بیماران")
        self.tabs.addTab(self.admin_tab, "مدیر")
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
        self.admin_full_name.returnPressed.connect(self.admin_submit_account)
        self.admin_username.returnPressed.connect(self.admin_submit_account)
        self.admin_password.returnPressed.connect(self.admin_submit_account)
        self.admin_confirm.returnPressed.connect(self.admin_submit_account)
        self.admin_login_username.returnPressed.connect(self.admin_submit_login)
        self.admin_login_password.returnPressed.connect(self.admin_submit_login)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self._apply_admin_state(self._current_admin_state())
        self._on_tab_changed(LOGIN_TAB_STAFF)
        if self.auto_discover:
            QTimer.singleShot(0, self.refresh_servers)

    def _build_server_panel(self):
        """Build LAN discovery/direct-address controls for staff and patients."""
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.server_combo = None
        self.refresh_button = None
        self.manual_toggle = None
        self.discovery_status = None
        if self.auto_discover:
            layout.addWidget(QLabel("سرور روی شبکهٔ محلی"))
            server_row = QHBoxLayout()
            self.server_combo = QComboBox()
            self.server_combo.setMinimumWidth(240)
            self.server_combo.currentIndexChanged.connect(self._server_changed)
            server_row.addWidget(self.server_combo, 1)
            self.refresh_button = QPushButton("جستجوی مجدد")
            self.refresh_button.clicked.connect(self.refresh_servers)
            server_row.addWidget(self.refresh_button)
            layout.addLayout(server_row)
            self.discovery_status = QLabel("در حال جستجوی سرور روی شبکهٔ محلی…")
            self.discovery_status.setObjectName("muted")
            self.discovery_status.setWordWrap(True)
            layout.addWidget(self.discovery_status)
            self.manual_toggle = QPushButton("نشانی دستی")
            self.manual_toggle.setCheckable(True)
            self.manual_toggle.toggled.connect(self._toggle_manual)
            layout.addWidget(self.manual_toggle)
        else:
            layout.addWidget(QLabel("اتصال مستقیم"))
        self.manual_box = QWidget()
        manual_layout = QVBoxLayout(self.manual_box)
        manual_layout.setContentsMargins(0, 0, 0, 0)
        manual_layout.setSpacing(6)
        manual_layout.addWidget(QLabel("نشانی سرور"))
        self.address = QLineEdit(getattr(self.window, "default_address", ""))
        manual_layout.addWidget(self.address)
        manual_hint = QLabel("نمونه: 192.168.1.10:8765")
        manual_hint.setObjectName("muted")
        manual_hint.setWordWrap(True)
        manual_layout.addWidget(manual_hint)
        layout.addWidget(self.manual_box)
        self.manual_box.setVisible(not self.auto_discover)
        return panel

    def _build_staff_tab(self):
        staff = QWidget()
        staff_box = QFormLayout(staff)
        staff_box.setLabelAlignment(Qt.AlignRight)
        self.username = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.Password)
        staff_box.addRow("نام کاربری", self.username)
        staff_box.addRow("رمز عبور", self.password)
        return staff

    def _build_patient_tab(self):
        patient = QWidget()
        patient_box = QFormLayout(patient)
        patient_box.setLabelAlignment(Qt.AlignRight)
        self.national_id = QLineEdit()
        patient_box.addRow("کد ملی", self.national_id)
        return patient

    def _build_admin_tab(self):
        admin = QWidget()
        layout = QVBoxLayout(admin)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)
        self.admin_status = QLabel()
        self.admin_status.setWordWrap(True)
        self.admin_status.setObjectName("muted")
        layout.addWidget(self.admin_status)
        self.admin_error = QLabel()
        self.admin_error.setWordWrap(True)
        self.admin_error.setStyleSheet(f"color: {COLORS['red']};")
        self.admin_error.hide()
        layout.addWidget(self.admin_error)
        self.admin_stack = QStackedWidget()
        self.admin_setup_form = self._build_admin_setup_form()
        self.admin_login_form = self._build_admin_login_form()
        self.admin_disabled_page = QWidget()
        disabled_layout = QVBoxLayout(self.admin_disabled_page)
        disabled_layout.setContentsMargins(0, 8, 0, 8)
        disabled_label = QLabel(
            "ورود مدیر فقط روی دستگاه مدیر که پایگاه داده روی آن قرار دارد ممکن است. "
            "در حالت اتصال به سرور دیگر، از زبانه‌های کارمندان یا بیماران استفاده کنید.")
        disabled_label.setWordWrap(True)
        disabled_layout.addWidget(disabled_label)
        disabled_layout.addStretch(1)
        self.admin_stack.addWidget(self.admin_setup_form)
        self.admin_stack.addWidget(self.admin_login_form)
        self.admin_stack.addWidget(self.admin_disabled_page)
        # A read-only probe can fail (permission error, corrupt file, etc.).
        # This page shows that concrete error instead of a generic network
        # message and keeps the retry button available.
        self.admin_issue_page = QWidget()
        issue_layout = QVBoxLayout(self.admin_issue_page)
        issue_layout.setContentsMargins(0, 8, 0, 8)
        self.admin_issue_label = QLabel()
        self.admin_issue_label.setWordWrap(True)
        issue_layout.addWidget(self.admin_issue_label)
        issue_layout.addStretch(1)
        self.admin_stack.addWidget(self.admin_issue_page)
        layout.addWidget(self.admin_stack)
        self.admin_retry = QPushButton("بررسی دوباره")
        self.admin_retry.clicked.connect(self.retry_admin_state)
        layout.addWidget(self.admin_retry)
        layout.addStretch(1)
        # Convenient aliases for callers/tests that refer to the two states.
        self.admin_setup = self.admin_setup_form
        self.admin_login = self.admin_login_form
        return admin

    def _build_admin_setup_form(self):
        form = QWidget()
        layout = QFormLayout(form)
        layout.setLabelAlignment(Qt.AlignRight)
        self.admin_full_name = QLineEdit()
        self.admin_username = QLineEdit()
        self.admin_password = QLineEdit()
        self.admin_password.setEchoMode(QLineEdit.Password)
        self.admin_confirm = QLineEdit()
        self.admin_confirm.setEchoMode(QLineEdit.Password)
        layout.addRow("نام و نام خانوادگی", self.admin_full_name)
        layout.addRow("نام کاربری", self.admin_username)
        layout.addRow("رمز عبور", self.admin_password)
        layout.addRow("تکرار رمز عبور", self.admin_confirm)
        self.admin_submit = QPushButton("ساخت حساب مدیر و ورود")
        self.admin_submit.setObjectName("primary")
        self.admin_submit.clicked.connect(self.admin_submit_account)
        layout.addRow(self.admin_submit)
        return form

    def _build_admin_login_form(self):
        form = QWidget()
        layout = QFormLayout(form)
        layout.setLabelAlignment(Qt.AlignRight)
        self.admin_login_username = QLineEdit()
        self.admin_login_password = QLineEdit()
        self.admin_login_password.setEchoMode(QLineEdit.Password)
        layout.addRow("نام کاربری", self.admin_login_username)
        layout.addRow("رمز عبور", self.admin_login_password)
        self.admin_login_submit = QPushButton("ورود مدیر")
        self.admin_login_submit.setObjectName("primary")
        self.admin_login_submit.clicked.connect(self.admin_submit_login)
        layout.addRow(self.admin_login_submit)
        return form

    # ------------------------------------------------------------------
    # Admin state and tab rendering
    # ------------------------------------------------------------------

    def _current_admin_state(self):
        """Return the startup/refresh admin state supplied by ``MainWindow``."""
        state = getattr(self.window, "admin_state", None)
        if not isinstance(state, dict):
            state = {
                "configured": False, "exists": False,
                "error": None, "error_code": None,
            }
        return state

    def _apply_admin_state(self, state):
        """Render the admin tab from a read-only local admin-state result.

        The admin tab never decides to create a database here. It only picks
        which form to show: account creation when no local manager exists,
        login when one exists, and a concrete error page otherwise.
        """
        self.admin_state = state if isinstance(state, dict) else {}
        self.admin_error.clear()
        self.admin_error.hide()
        if not self.admin_enabled:
            self.admin_status.setText(
                "ورود مدیر در حالت اتصال به سرور دیگر غیرفعال است.")
            self.admin_stack.setCurrentIndex(self.ADMIN_PAGE_DISABLED)
            self.admin_retry.hide()
            return
        self.admin_retry.show()
        error = self.admin_state.get("error")
        if error:
            self.admin_status.setText(
                "وضعیت حساب مدیر روی این دستگاه قابل خواندن نیست.")
            self.admin_issue_label.setText(str(error))
            self.admin_stack.setCurrentIndex(self.ADMIN_PAGE_ISSUE)
            return
        if self.admin_state.get("configured"):
            self.admin_status.setText(
                "حساب مدیر روی این دستگاه ساخته شده است. "
                "برای ورود، نام کاربری و رمز عبور مدیر را وارد کنید.")
            self.admin_stack.setCurrentIndex(self.ADMIN_PAGE_LOGIN)
            self.admin_login_username.setFocus()
        else:
            self.admin_status.setText(
                "هنوز حساب مدیری روی این دستگاه ساخته نشده است. "
                "برای استفاده از داشبورد مدیر، حساب مدیر این دستگاه را بسازید.")
            self.admin_stack.setCurrentIndex(self.ADMIN_PAGE_SETUP)
            self.admin_full_name.setFocus()

    def _on_tab_changed(self, index):
        """Keep LAN controls on staff/patient tabs and admin controls local."""
        if not hasattr(self, "server_panel"):
            return
        is_admin = index == LOGIN_TAB_ADMIN
        # Discovery and manual server address are LAN concepts. The manager
        # tab always talks to the loopback host, so those controls are hidden.
        self.server_panel.setVisible(not is_admin)
        self.enter.setVisible(not is_admin)
        self.error.setText("")
        if is_admin:
            self._refresh_admin_state()

    def _refresh_admin_state(self):
        """Re-run the read-only admin probe in a worker thread."""
        if not self.admin_enabled:
            self._apply_admin_state(self._current_admin_state())
            return
        probe = getattr(self.window, "probe_admin_state", None)
        if probe is None:
            self._apply_admin_state(self._current_admin_state())
            return

        def done(state, error):
            if error is not None:
                self._apply_admin_state({
                    "configured": False, "exists": False,
                    "error": f"بررسی وضعیت حساب مدیر ممکن نشد: {error}",
                    "error_code": "probe_failed",
                })
                return
            self._apply_admin_state(state or {})

        self.window.run(probe, done)

    def retry_admin_state(self):
        """Retry the read-only admin-state check from the admin tab."""
        if not self.admin_enabled:
            return
        self.admin_retry.setEnabled(False)
        probe = getattr(self.window, "probe_admin_state", None)

        def done(state, error):
            self.admin_retry.setEnabled(True)
            if error is not None:
                self._apply_admin_state({
                    "configured": False, "exists": False,
                    "error": f"بررسی وضعیت حساب مدیر ممکن نشد: {error}",
                    "error_code": "probe_failed",
                })
                return
            self._apply_admin_state(state or {})

        if probe is None:
            self.admin_retry.setEnabled(True)
            self._apply_admin_state(self._current_admin_state())
            return
        self.window.run(probe, done)

    # ------------------------------------------------------------------
    # LAN server selection (staff and patient tabs only)
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Staff and patient login
    # ------------------------------------------------------------------

    def submit(self):
        """Authenticate a staff or patient account against the selected LAN server."""
        index = self.tabs.currentIndex()
        if index == LOGIN_TAB_ADMIN:
            # The admin tab has its own submit buttons; the shared button is
            # hidden there, and this guard protects keyboard-triggered calls.
            return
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
        is_staff = index == LOGIN_TAB_STAFF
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
                self.error.setText(
                    str(error) if isinstance(error, QanunError) else f"خطا: {error}")
                return
            user, health = result
            try:
                # Persisting a convenience preference must never turn a
                # successful login into a failure.
                save_last_server(QSettings(), base, health.get("server_id", ""))
            except Exception:
                pass
            self.window.attach(
                user, origin="staff" if is_staff else "patient")

        self.window.run(work, done)

    # ------------------------------------------------------------------
    # Local administrator setup and login
    # ------------------------------------------------------------------

    def _show_admin_error(self, message):
        self.admin_error.setText(str(message))
        self.admin_error.show()

    def _start_local_host(self):
        """Start the local host on the GUI thread.

        Starting the host may show the firewall confirmation dialog, which
        must run on the GUI thread. The listener itself starts quickly; only
        the explicit admin setup/login action triggers this path.
        """
        host = getattr(self.window, "local_host", None)
        if host is None:
            raise RuntimeError(
                "ورود مدیر فقط روی دستگاه مدیر که پایگاه داده روی آن قرار دارد ممکن است.")
        if not host.is_running:
            host.start()
            warning = getattr(host, "firewall_warning", "")
            if warning:
                self.window.show_notice(warning)
        return host

    def admin_submit_account(self):
        """Create the sole local manager and open the manager dashboard."""
        if not self.admin_enabled:
            return
        full_name = self.admin_full_name.text().strip()
        username = self.admin_username.text().strip()
        password = self.admin_password.text()
        confirm = self.admin_confirm.text()
        if not full_name or not username:
            self._show_admin_error("نام و نام خانوادگی و نام کاربری را وارد کنید.")
            return
        if not password:
            self._show_admin_error("رمز عبور را وارد کنید.")
            return
        if password != confirm:
            self._show_admin_error("رمز عبور و تکرار آن یکسان نیستند.")
            return
        self.admin_error.clear()
        self.admin_error.hide()
        self.admin_submit.setEnabled(False)
        self.admin_submit.setText("در حال ساخت حساب…")
        try:
            host = self._start_local_host()
        except Exception as error:
            self.admin_submit.setEnabled(True)
            self.admin_submit.setText("ساخت حساب مدیر و ورود")
            self._show_admin_error(str(error))
            return
        client = host.client()

        def work():
            return client.admin_setup(username, password, full_name)

        def done(user, error):
            self.admin_submit.setEnabled(True)
            self.admin_submit.setText("ساخت حساب مدیر و ورود")
            if error is not None:
                message = (
                    str(error) if isinstance(error, QanunError) else f"خطا: {error}")
                # A concurrent setup attempt may have created the manager
                # first; refresh the tab so it switches to the login form.
                if "از قبل" in message:
                    try:
                        self.window.admin_state = host.probe_state()
                        self._apply_admin_state(self.window.admin_state)
                    except Exception:
                        pass
                self._show_admin_error(message)
                return
            self.window.client = client
            self.window.attach(user, origin="admin")

        self.window.run(work, done)

    def admin_submit_login(self):
        """Authenticate the local manager against the loopback host."""
        if not self.admin_enabled:
            return
        username = self.admin_login_username.text().strip()
        password = self.admin_login_password.text()
        if not username or not password:
            self._show_admin_error("نام کاربری و رمز عبور را وارد کنید.")
            return
        self.admin_error.clear()
        self.admin_error.hide()
        self.admin_login_submit.setEnabled(False)
        self.admin_login_submit.setText("در حال ورود…")
        try:
            host = self._start_local_host()
        except Exception as error:
            self.admin_login_submit.setEnabled(True)
            self.admin_login_submit.setText("ورود مدیر")
            self._show_admin_error(str(error))
            return
        client = host.client()

        def work():
            return client.admin_login(username, password)

        def done(user, error):
            self.admin_login_submit.setEnabled(True)
            self.admin_login_submit.setText("ورود مدیر")
            if error is not None:
                self._show_admin_error(
                    str(error) if isinstance(error, QanunError) else f"خطا: {error}")
                return
            self.window.client = client
            self.window.attach(user, origin="admin")

        self.window.run(work, done)

    def reset(self, tab=None):
        """Clear credentials and return to the originating login tab."""
        self.password.clear()
        self.national_id.clear()
        self.error.setText("")
        self.enter.setEnabled(True)
        self.enter.setText("ورود")
        self.admin_password.clear()
        self.admin_confirm.clear()
        self.admin_login_password.clear()
        self.admin_error.clear()
        self.admin_error.hide()
        self.admin_submit.setEnabled(True)
        self.admin_submit.setText("ساخت حساب مدیر و ورود")
        self.admin_login_submit.setEnabled(True)
        self.admin_login_submit.setText("ورود مدیر")
        target = LOGIN_TAB_STAFF if tab is None else int(tab)
        if target not in (LOGIN_TAB_STAFF, LOGIN_TAB_PATIENT, LOGIN_TAB_ADMIN):
            target = LOGIN_TAB_STAFF
        if target == LOGIN_TAB_ADMIN and not self.admin_enabled:
            target = LOGIN_TAB_STAFF
        if self.tabs.currentIndex() != target:
            self.tabs.setCurrentIndex(target)
        else:
            self._on_tab_changed(target)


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
