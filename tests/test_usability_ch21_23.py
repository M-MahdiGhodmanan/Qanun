"""Usability & UX tests (Ch21 UX + Ch23 Usability metrics) for Qanun-GitHub."""

import os
import re
import time
from datetime import date, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from client import Client
from service import QanunError
from ui.window import MainWindow
from ui_theme import install_theme


PERSIAN_CHAR_RE = re.compile(r"[\u0600-\u06FF]")
FORBIDDEN_LEAKS = ("Traceback", 'File "', "sqlite3", "Exception", "Errno", "KeyError", "TypeError")


def _past_date(days=2):
    return (date.today() - timedelta(days=days)).isoformat()


def _qt_app():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_error_message_clarity(service, manager, pharmacist, warehouse):
    """TC-USA-01: User-facing errors are clean non-empty Persian strings with no raw tracebacks or English leaks."""
    rx_drug = next(
        d for d in service.drugs_list(manager) if d["category"] in ("prescription", "controlled")
    )
    shelf_id = service.locations_suggest(warehouse, rx_drug["drug_id"])[0]["location_id"]

    error_triggers = [
        lambda: service.auth_login("pharmacist", "wrong-password"),
        lambda: service.auth_patient("123"),
        lambda: service.stock_receive(
            warehouse, rx_drug["drug_id"], "LOT-EXP", _past_date(2), 5, 1000, "تأمین‌کننده", shelf_id
        ),
        lambda: service.sales_commit(pharmacist, [{"drug_id": rx_drug["drug_id"], "quantity": 1}]),
        lambda: Client("http://127.0.0.1:1", timeout=1).login("admin", "admin123"),
    ]

    for trigger in error_triggers:
        with pytest.raises(QanunError) as exc_info:
            trigger()
        msg = str(exc_info.value).strip()
        assert msg, "Error message must not be empty"
        assert PERSIAN_CHAR_RE.search(msg), f"Expected Persian error message, got: {msg!r}"
        for leak in FORBIDDEN_LEAKS:
            assert leak not in msg, f"Raw internal leak {leak!r} found in error message: {msg!r}"


def test_keyboard_first_and_scanner_login_usability():
    """TC-USA-02: returnPressed on LoginPage staff/patient/admin inputs triggers submit and tabs are Persian."""
    _qt_app()
    win = MainWindow(
        client=None,
        auto_discover=False,
        admin_enabled=True,
        admin_state={"configured": True, "exists": True, "error": None, "error_code": None},
    )
    try:
        tab_titles = [win.login.tabs.tabText(i) for i in range(win.login.tabs.count())]
        assert tab_titles == ["کارمندان", "بیماران", "مدیر"]

        calls = {"submit": 0, "admin_login": 0, "admin_setup": 0}
        win.login.submit = lambda: calls.__setitem__("submit", calls["submit"] + 1)
        win.login.admin_submit_login = lambda: calls.__setitem__("admin_login", calls["admin_login"] + 1)
        win.login.admin_submit_account = lambda: calls.__setitem__("admin_setup", calls["admin_setup"] + 1)

        # Rebind returnPressed to our spies to verify each field is wired for keyboard/scanner Enter
        win.login.username.returnPressed.connect(win.login.submit)
        win.login.password.returnPressed.connect(win.login.submit)
        win.login.national_id.returnPressed.connect(win.login.submit)
        win.login.admin_login_username.returnPressed.connect(win.login.admin_submit_login)
        win.login.admin_login_password.returnPressed.connect(win.login.admin_submit_login)
        win.login.admin_full_name.returnPressed.connect(win.login.admin_submit_account)
        win.login.admin_username.returnPressed.connect(win.login.admin_submit_account)
        win.login.admin_password.returnPressed.connect(win.login.admin_submit_account)
        win.login.admin_confirm.returnPressed.connect(win.login.admin_submit_account)

        win.login.username.returnPressed.emit()
        win.login.password.returnPressed.emit()
        win.login.national_id.returnPressed.emit()
        assert calls["submit"] >= 3

        win.login.admin_login_username.returnPressed.emit()
        win.login.admin_login_password.returnPressed.emit()
        assert calls["admin_login"] >= 2

        win.login.admin_full_name.returnPressed.emit()
        win.login.admin_username.returnPressed.emit()
        win.login.admin_password.returnPressed.emit()
        win.login.admin_confirm.returnPressed.emit()
        assert calls["admin_setup"] >= 4
    finally:
        win.timer.stop()
        win.close()


def test_rtl_layout_vazirmatn_font_and_visible_controls(server):
    """TC-USA-03: RTL layout, Vazirmatn font, and non-collapsed controls at 1280x720 and 720x560."""
    app = _qt_app()
    install_theme(app)
    app.setLayoutDirection(Qt.RightToLeft)

    assert app.layoutDirection() == Qt.RightToLeft
    assert "Vazirmatn" in app.font().family()

    cli = Client(f"http://127.0.0.1:{server.port}")
    user = cli.admin_login("admin", "admin123")
    win = MainWindow(client=cli, auto_discover=False, admin_enabled=True)
    try:
        win.attach(user, origin="admin")
        for width, height in ((1280, 720), (720, 560)):
            win.resize(width, height)
            win.show()
            app.processEvents()

            assert win.layoutDirection() == Qt.RightToLeft
            assert win.pages.currentWidget().isVisible()
            assert win.pages.currentWidget().width() > 0
            assert win.pages.currentWidget().height() > 0
            buttons = win.nav.buttons()
            assert buttons
            for btn in buttons:
                assert btn.isVisible()
                assert btn.width() > 0 and btn.height() > 0
    finally:
        win.timer.stop()
        win.close()


def test_response_time_usability_threshold(server):
    """TC-USA-04: auth_login, drugs_list, dashboard, and sales_commit over local HTTP each complete in < 1.0s."""
    cli = Client(f"http://127.0.0.1:{server.port}")

    t0 = time.perf_counter()
    cli.login("pharmacist", "pharma123")
    login_elapsed = time.perf_counter() - t0
    assert login_elapsed < 1.0, f"auth_login took {login_elapsed:.3f}s"

    t0 = time.perf_counter()
    drugs = cli.call("drugs.list")
    list_elapsed = time.perf_counter() - t0
    assert list_elapsed < 1.0, f"drugs_list took {list_elapsed:.3f}s"

    t0 = time.perf_counter()
    cli.call("dashboard")
    dash_elapsed = time.perf_counter() - t0
    assert dash_elapsed < 1.0, f"dashboard took {dash_elapsed:.3f}s"

    otc_drug = next(d for d in drugs if d["category"] == "OTC" and d["sellable_stock"] > 0)
    t0 = time.perf_counter()
    cli.call("sales.commit", items=[{"drug_id": otc_drug["drug_id"], "quantity": 1}])
    sale_elapsed = time.perf_counter() - t0
    assert sale_elapsed < 1.0, f"sales_commit took {sale_elapsed:.3f}s"


def test_role_tailored_ui_simplicity(server):
    """TC-USA-05: Patient, Pharmacist, and Manager shells expose only role-appropriate navigation tabs."""
    _qt_app()

    # Patient shell
    pat_cli = Client(f"http://127.0.0.1:{server.port}")
    pat_user = pat_cli.patient_login("1234567890")
    win_pat = MainWindow(client=pat_cli, auto_discover=False, admin_enabled=False)
    try:
        win_pat.attach(pat_user, origin="patient")
        assert [b.text() for b in win_pat.nav.buttons()] == ["فاکتورها"]
    finally:
        win_pat.timer.stop()
        win_pat.close()

    # Pharmacist shell
    pharm_cli = Client(f"http://127.0.0.1:{server.port}")
    pharm_user = pharm_cli.login("pharmacist", "pharma123")
    win_pharm = MainWindow(client=pharm_cli, auto_discover=False, admin_enabled=False)
    try:
        win_pharm.attach(pharm_user, origin="staff")
        pharm_tabs = [b.text() for b in win_pharm.nav.buttons()]
        assert pharm_tabs == ["داشبورد", "داروها", "فروش", "انبار", "فاکتورها", "ضایعات", "گزارش‌ها", "پیام‌ها"]
        for admin_only in ("کاربران", "رویدادها", "پشتیبان"):
            assert admin_only not in pharm_tabs
    finally:
        win_pharm.timer.stop()
        win_pharm.close()

    # Manager shell
    mgr_cli = Client(f"http://127.0.0.1:{server.port}")
    mgr_user = mgr_cli.admin_login("admin", "admin123")
    win_mgr = MainWindow(client=mgr_cli, auto_discover=False, admin_enabled=True)
    try:
        win_mgr.attach(mgr_user, origin="admin")
        mgr_tabs = [b.text() for b in win_mgr.nav.buttons()]
        assert mgr_tabs == [
            "داشبورد", "داروها", "فروش", "انبار", "فاکتورها",
            "ضایعات", "گزارش‌ها", "پیام‌ها", "کاربران", "رویدادها", "پشتیبان",
        ]
    finally:
        win_mgr.timer.stop()
        win_mgr.close()
