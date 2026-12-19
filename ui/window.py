"""Main application window, login shell, and background RPC dispatch."""

from __future__ import annotations

import itertools
import threading

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QButtonGroup, QDialog, QFrame, QHBoxLayout, QLabel, QMainWindow,
    QMessageBox, QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from service import QanunError
from ui_theme import nav_icon

from .admin import AuditPage, BackupPage, UsersPage
from .catalog import CatalogPage
from .common import ROLE_NAMES, Form
from .login import DashboardPage, LoginPage
from .messages import MessagesPage
from .reports import ReportsPage
from .sales import InvoicesPage, SalePage, WastePage
from .stock import StockPage


NAV = {"dashboard": "داشبورد", "catalog": "داروها", "sale": "فروش", "stock": "انبار",
       "invoices": "فاکتورها", "waste": "ضایعات", "reports": "گزارش‌ها",
       "messages": "پیام‌ها", "users": "کاربران", "audit": "رویدادها", "backup": "پشتیبان"}


ICON_NAMES = {"dashboard", "catalog", "sale", "invoices", "audit"}


class _Emitter(QObject):
    """Qt signal bridge that delivers worker-thread results on the GUI thread."""
    signal = Signal(int, object, object)


class MainWindow(QMainWindow):
    """Application shell that owns the login flow, role navigation, and async RPC calls."""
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
        # RPC calls can block on the network, so run them off the GUI thread.
        # The Qt signal hops back to the GUI thread before invoking ``done``.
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
        # Navigation is only a usability filter; every RPC is re-authorized
        # on the server, so hiding a button is never the security boundary.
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
        # Poll the lightweight revision counter; never auto-refresh a page
        # while a poll or a write request is already in flight.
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
            # Only reload the visible page when another client changed data.
            if self.rev is not None and rev != self.rev:
                self.rev = rev
                page = self.pages.currentWidget()
                if getattr(page, "auto_refresh", False):
                    page.load()

        self.run(self.client.server_revision, done)

    def logout(self):
        def done(_result=None, _error=None):
            # Clear local credentials even if the logout RPC fails; a stale
            # token must never keep the shell accessible on a shared machine.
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
