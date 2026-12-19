"""Qanun entry point: the manager runs a server, everyone else connects over the LAN."""

from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path

from PySide6.QtCore import QLibraryInfo, QLockFile, Qt, QTranslator
from PySide6.QtWidgets import QApplication, QMessageBox

from client import Client
from server import Server
from ui import MainWindow
from ui_theme import STYLE, install_theme


def data_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def parse_args():
    parser = argparse.ArgumentParser(prog="Qanun", description="سامانهٔ داروخانهٔ قانون")
    parser.add_argument("--server", action="store_true", help="میزبانی پایگاه داده روی این سیستم")
    parser.add_argument("--host", default="0.0.0.0", help="نشانی شنود سرور")
    parser.add_argument("--port", type=int, default=8765, help="درگاه سرور")
    parser.add_argument("--db", default=None, help="مسیر فایل پایگاه داده")
    parser.add_argument("--demo", action="store_true", help="ساخت دادهٔ نمونه در شروع")
    parser.add_argument("--fresh-demo", action="store_true", help="پاک‌سازی و ساخت دوبارهٔ دادهٔ نمونه")
    parser.add_argument("--connect", default=None, help="نشانی سرور مدیر، مثلاً 192.168.1.10:8765")
    return parser.parse_args()


def main():
    args = parse_args()
    db_path = Path(args.db) if args.db else data_dir() / "qanun.sqlite3"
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
    lock = None
    server = None
    if args.server:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        lock = QLockFile(str(db_path) + ".lock")
        lock.setStaleLockTime(0)
        if not lock.tryLock(100):
            QMessageBox.critical(None, "قانون",
                                 "یک نمونهٔ دیگر از سرور روی همین پایگاه داده در حال اجراست.")
            return 1
        try:
            server = Server(db_path, host=args.host, port=args.port,
                            demo=args.demo or args.fresh_demo)
        except OSError as error:
            QMessageBox.critical(None, "قانون", f"راه‌اندازی سرور ممکن نشد: {error}")
            return 1
        server.start()
        lan = socket.gethostbyname(socket.gethostname())
        address = f"127.0.0.1:{server.port}"
        print(f"Qanun server ready: http://{lan}:{server.port} (local: http://{address})")
    else:
        address = args.connect or "127.0.0.1:8765"
    base = address if address.startswith(("http://", "https://")) else f"http://{address}"
    window = MainWindow(Client(base))
    window.show()
    code = app.exec()
    if server is not None:
        server.stop()
    if lock is not None:
        lock.unlock()
    return code


if __name__ == "__main__":
    sys.exit(main())
