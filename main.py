"""Qanun entry point: the manager runs a server, everyone else connects over the LAN.

In server mode this process opens the SQLite database, starts the threaded
JSON-RPC service, and also opens the desktop GUI against that local server.
In client mode it connects the GUI to another machine's server. A Qt lock
file prevents two server processes from sharing the same database path.
"""

from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLockFile, Qt, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

import firewall
import firewall_helper
from client import Client
from server import Server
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


def is_loopback_host(host):
    """Return whether a bind host only accepts local connections."""
    value = str(host or "").strip().lower()
    return value in ("localhost", "::1") or value.startswith("127.")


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
    # Server mode holds a per-database lock so two processes cannot compete
    # for the same SQLite file; client mode never opens the database directly.
    lock = None
    server = None
    firewall_notice = ""
    if args.server:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(db_path) + ".lock")
        lock.setStaleLockTime(0)
        if not lock.tryLock(100):
            QMessageBox.critical(None, "قانون",
                                 "یک نمونهٔ دیگر از سرور روی همین پایگاه داده در حال اجراست.")
            return 1
        # A loopback-only server cannot be reached by LAN clients, so do not
        # advertise it through UDP discovery.
        enable_discovery = not args.no_discovery and not is_loopback_host(args.host)
        try:
            server = Server(
                db_path, host=args.host, port=args.port,
                demo=args.demo or args.fresh_demo,
                discovery_port=args.discovery_port,
                display_name=args.name,
                enable_discovery=enable_discovery,
            )
        except (OSError, ValueError) as error:
            lock.unlock()
            QMessageBox.critical(None, "قانون", f"راه‌اندازی سرور ممکن نشد: {error}")
            return 1
        server.start()
        if not args.no_firewall and not is_loopback_host(args.host):
            # PyInstaller one-file builds unpack a temporary child executable
            # under %TEMP%; scoping a persistent firewall rule to that path
            # would break on the next launch. Frozen builds therefore use
            # port-scoped rules, while source runs can target the real script.
            program = None
            if not getattr(sys, "frozen", False):
                program = firewall.resolve_listening_program(server.port)
            udp_port = server.discovery_port or args.discovery_port or 8766
            outcome = prepare_firewall(server.port, udp_port, program=program)
            if outcome.get("local_only"):
                firewall_notice = outcome.get("message", "")
                bound_port = server.port
                server.stop()
                try:
                    # Keep the manager usable locally without exposing an
                    # unreachable UDP advertisement to the LAN.
                    server = Server(
                        db_path, host="127.0.0.1", port=bound_port,
                        demo=args.demo or args.fresh_demo,
                        discovery_port=args.discovery_port,
                        display_name=args.name,
                        enable_discovery=False,
                    )
                    server.start()
                except (OSError, ValueError) as error:
                    server = None
                    lock.unlock()
                    QMessageBox.critical(None, "قانون",
                                         f"راه‌اندازی سرور ممکن نشد: {error}")
                    return 1
        try:
            lan = socket.gethostbyname(socket.gethostname())
        except OSError:
            lan = "127.0.0.1"
        address = f"127.0.0.1:{server.port}"
        print(f"Qanun server ready: http://{lan}:{server.port} (local: http://{address})")
        window = MainWindow(Client(f"http://{address}"))
        window.show()
        if firewall_notice:
            window.show_notice(firewall_notice)
    else:
        if args.connect:
            window = MainWindow(Client(base_url(args.connect)))
        elif args.no_discovery:
            window = MainWindow(None, auto_discover=False,
                                default_address="127.0.0.1:8765")
        else:
            window = MainWindow(None, auto_discover=True)
        window.show()
    try:
        code = app.exec()
    finally:
        if server is not None:
            server.stop()
        if lock is not None:
            lock.unlock()
    return code


if __name__ == "__main__":
    sys.exit(main())
