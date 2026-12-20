"""Qanun entry point: the manager host owns SQLite, everyone else uses the LAN.

The local host controller owns the per-database process lock and the threaded
JSON-RPC service. A normal launch performs a read-only admin-state check and
only hosts automatically when an existing local database already has a
manager. Client mode connects the GUI to another machine's server.
"""

from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, Qt, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

import firewall
import firewall_helper
from client import Client
from local_host import LocalHost, LocalHostError, probe_admin_state
from ui import MainWindow
from ui.common import base_url
from ui_theme import STYLE, install_theme


def data_dir():
    """Return the writable directory for bundled data next to the executable.

    Frozen PyInstaller builds keep the database beside ``Qanun.exe``; source
    runs keep it beside ``main.py``.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def parse_args():
    """Parse command-line options for server or client operation."""
    parser = argparse.ArgumentParser(prog="Qanun", description="سامانهٔ داروخانهٔ قانون")
    parser.add_argument("--server", action="store_true", help="میزبانی پایگاه داده روی این سیستم")
    parser.add_argument("--host", default="0.0.0.0", help="نشانی شنود سرور")
    parser.add_argument("--port", type=int, default=8765, help="درگاه سرور")
    parser.add_argument("--db", default=None, help="مسیر فایل پایگاه داده")
    parser.add_argument("--demo", action="store_true", help="ساخت دادهٔ نمونه در شروع")
    parser.add_argument("--fresh-demo", action="store_true", help="پاک‌سازی و ساخت دوبارهٔ دادهٔ نمونه")
    parser.add_argument("--connect", default=None, help="نشانی سرور مدیر، مثلاً 192.168.1.10:8765")
    parser.add_argument("--name", default=None, help="نام نمایشی سرور در جستجوی شبکه")
    parser.add_argument("--discovery-port", type=int, default=8766,
                        help="درگاه UDP معرفی سرور (پیش‌فرض 8766)")
    parser.add_argument("--no-discovery", action="store_true",
                        help="غیرفعال‌سازی جستجوی خودکار سرور")
    parser.add_argument("--no-firewall", action="store_true",
                        help="رد کردن بررسی خودکار فایروال ویندوز")
    parser.add_argument("--firewall-helper", action="store_true",
                        help=argparse.SUPPRESS)
    return parser.parse_args()


def ask_firewall_permission(tcp_port, udp_port):
    """Ask the manager before requesting Windows UAC elevation."""
    box = QMessageBox()
    box.setIcon(QMessageBox.Question)
    box.setWindowTitle("قانون — دسترسی شبکه")
    box.setText("برای دسترسی سایر رایانه‌های شبکهٔ محلی، ویندوز نیاز به اجازهٔ شما دارد.")
    box.setInformativeText(
        f"قانون قواعد ورودی TCP {tcp_port} و UDP {udp_port} را فقط برای شبکهٔ محلی اضافه می‌کند. "
        "ممکن است ویندوز پنجرهٔ کنترل حساب کاربری را نمایش دهد.")
    accept = box.addButton("تأیید و ادامه", QMessageBox.AcceptRole)
    box.addButton("فقط روی همین رایانه", QMessageBox.RejectRole)
    box.setDefaultButton(accept)
    box.exec()
    return box.clickedButton() is accept


def prepare_firewall(tcp_port, udp_port, program=None):
    """Check rules, ask once if needed, and request UAC elevation."""
    status = firewall.firewall_status(tcp_port=tcp_port, udp_port=udp_port)
    if not status.get("supported", True) or status.get("status") == "unavailable":
        return {"ok": True, "local_only": False, "status": "unavailable", "message": ""}
    if status.get("ok"):
        return {"ok": True, "local_only": False, "status": "exists", "message": ""}
    if not ask_firewall_permission(tcp_port, udp_port):
        manual = "\n".join(status.get("manual_commands", []))
        return {
            "ok": False,
            "local_only": True,
            "status": "declined",
            "message": "دسترسی شبکه‌ای فعال نشد؛ سرور فقط روی همین رایانه در دسترس است. "
                       "برای فعال‌سازی دستی این فرمان‌ها را اجرا کنید:\n" + manual,
            "manual_commands": status.get("manual_commands", []),
        }
    result = firewall.launch_elevated_helper(
        tcp_port=tcp_port,
        udp_port=udp_port,
        program=program,
        status_provider=lambda: firewall.firewall_status(
            tcp_port=tcp_port, udp_port=udp_port),
        wait_seconds=8.0,
    )
    if result.get("ok"):
        return {"ok": True, "local_only": False,
                "status": result.get("status", "added"), "message": ""}
    manual = "\n".join(status.get("manual_commands", []))
    return {
        "ok": False,
        "local_only": True,
        "status": result.get("status", "failed"),
        "message": "افزودن خودکار قاعدهٔ فایروال انجام نشد؛ سرور فقط روی همین رایانه در دسترس است. "
                   "برای فعال‌سازی دستی این فرمان‌ها را اجرا کنید:\n" + manual,
        "manual_commands": status.get("manual_commands", []),
    }


def main():
    """Configure Qt/Persian RTL, start an optional server, and run the GUI."""
    # The elevated helper reuses this executable but must run without Qt or
    # the GUI argparse options; dispatch it before creating the application.
    if "--firewall-helper" in sys.argv[1:]:
        return firewall_helper.main(sys.argv[1:])
    args = parse_args()
    db_path = Path(args.db) if args.db else data_dir() / "qanun.sqlite3"
    # --fresh-demo is destructive only for the explicitly chosen DB path:
    # remove the database, WAL/SHM sidecars, and stale single-instance lock.
    if args.server and args.fresh_demo:
        for suffix in ("", "-wal", "-shm", ".lock"):
            Path(str(db_path) + suffix).unlink(missing_ok=True)
    app = QApplication(sys.argv)
    app.setApplicationName("Qanun")
    app.setOrganizationName("Qanun")
    install_theme(app)
    app.setStyleSheet(STYLE)
    app.setLayoutDirection(Qt.RightToLeft)
    translator = QTranslator(app)
    if translator.load("qtbase_fa", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(translator)

    def handle_firewall(tcp_port, udp_port):
        """Run the existing firewall permission/UAC flow for the local host.

        PyInstaller one-file builds unpack a temporary child executable under
        %TEMP%; scoping a persistent firewall rule to that path would break on
        the next launch. Frozen builds therefore use port-scoped rules, while
        source runs can target the real script.
        """
        program = None
        if not getattr(sys, "frozen", False):
            program = firewall.resolve_listening_program(tcp_port)
        return prepare_firewall(tcp_port, udp_port, program=program)

    # The startup check is strictly read-only: it never creates a database,
    # never creates an administrator, and never shows admin setup UI. It only
    # decides whether an existing local admin database should be hosted for
    # LAN staff/patient clients.
    startup_state = probe_admin_state(db_path)
    host = None
    startup_notice = ""

    if args.connect:
        # Remote client-only mode: the administrator tab is disabled because
        # manager authentication is only allowed on the administrator machine.
        window = MainWindow(
            Client(base_url(args.connect)), local_host=None, admin_enabled=False)
    else:
        try:
            host = LocalHost(
                db_path,
                host=args.host,
                port=args.port,
                demo=args.demo or args.fresh_demo,
                discovery_port=args.discovery_port,
                display_name=args.name,
                enable_discovery=not args.no_discovery,
                enable_firewall=not args.no_firewall,
                firewall_handler=handle_firewall,
            )
        except LocalHostError as error:
            # Invalid database path (for example a UNC network share) is a
            # configuration error, so report it before opening the window.
            QMessageBox.critical(None, "قانون", error.message)
            return 1
        should_host = args.server or (
            startup_state.get("configured")
            and startup_state.get("error_code") is None)
        started = False
        if should_host:
            try:
                host.start()
                started = True
            except LocalHostError as error:
                if args.server:
                    QMessageBox.critical(None, "قانون", error.message)
                    return 1
                # An existing admin database could not be hosted right now
                # (for example the port is busy). Keep the app usable as a
                # client and show the concrete reason on the admin tab.
                startup_notice = error.message
        if started:
            local_client = host.client()
            address = f"127.0.0.1:{host.server.port}"
            try:
                lan = socket.gethostbyname(socket.gethostname())
            except OSError:
                lan = "127.0.0.1"
            print(f"Qanun server ready: http://{lan}:{host.server.port} "
                  f"(local: http://{address})")
            window = MainWindow(
                local_client,
                local_host=host,
                admin_enabled=True,
                admin_state=host.probe_state(),
            )
            if host.firewall_warning:
                window.show_notice(host.firewall_warning)
        else:
            # Pure client until the user explicitly opens the admin tab and
            # submits the local manager creation form.
            if args.no_discovery:
                window = MainWindow(
                    None,
                    auto_discover=False,
                    default_address="127.0.0.1:8765",
                    local_host=host,
                    admin_enabled=True,
                    admin_state=startup_state,
                )
            else:
                window = MainWindow(
                    None,
                    auto_discover=True,
                    local_host=host,
                    admin_enabled=True,
                    admin_state=startup_state,
                )
        if startup_notice:
            window.show_notice(startup_notice)
    window.show()
    try:
        code = app.exec()
    finally:
        if host is not None:
            host.stop()
    return code


if __name__ == "__main__":
    sys.exit(main())
