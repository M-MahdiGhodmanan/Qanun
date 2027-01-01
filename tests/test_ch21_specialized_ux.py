"""Chapter 21 tests: Real-world network loss, responsive display sizes, and barcode scanner input."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client import Client
from server import Server


def _wait_ui(app, predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for UI state")


def test_network_unreachable_shows_persian_error_without_crash():
    """Ch21 Network Landscape: Unreachable server displays clean Persian error on login page."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from ui import MainWindow
    from ui_theme import STYLE, install_theme

    app = QApplication.instance() or QApplication([])
    install_theme(app)
    app.setStyleSheet(STYLE)
    app.setLayoutDirection(Qt.RightToLeft)

    win = MainWindow(Client("http://127.0.0.1:1"))
    try:
        win.show()
        win.login.address.setText("127.0.0.1:1")
        win.login.username.setText("admin")
        win.login.password.setText("admin123")
        win.login.submit()
        _wait_ui(app, lambda: win.login.enter.isEnabled() and bool(win.login.error.text()))
        assert "ارتباط با سرور" in win.login.error.text()
        assert win.stack.currentIndex() == 0
    finally:
        win.timer.stop()
        win.close()
        win.deleteLater()
        app.processEvents()


def test_responsive_display_sizes_and_rtl_layout(tmp_path):
    """Ch21 UX/Display: Verify MainWindow renders cleanly at 1280x720 and compact 720x560."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from ui import MainWindow
    from ui_theme import STYLE, install_theme

    app = QApplication.instance() or QApplication([])
    install_theme(app)
    app.setStyleSheet(STYLE)
    app.setLayoutDirection(Qt.RightToLeft)

    srv = Server(tmp_path / "ux.sqlite3", host="127.0.0.1", port=0, demo=True).start()
    try:
        base_url = f"http://127.0.0.1:{srv.port}"
        win = MainWindow(Client(base_url))
        try:
            for width, height in ((1280, 720), (720, 560)):
                win.resize(width, height)
                win.show()
                app.processEvents()
                assert win.layoutDirection() == Qt.RightToLeft

            win.login.address.setText(base_url)
            win.login.username.setText("pharmacist")
            win.login.password.setText("pharma123")
            win.login.submit()
            _wait_ui(app, lambda: win.stack.currentIndex() == 1)

            for width, height in ((1280, 720), (720, 560)):
                win.resize(width, height)
                app.processEvents()
                assert win.shell is not None and win.shell.isVisible()
        finally:
            win.timer.stop()
            win.close()
            win.deleteLater()
            app.processEvents()
    finally:
        srv.stop()
