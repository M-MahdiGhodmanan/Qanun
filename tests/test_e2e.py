"""End-to-end tests for the packaged Qanun.exe server and Qt UI."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client import Client
from server import Server
from service import QanunError

EXE_PATH = (
    Path(__file__).resolve().parents[2]
    / "win_release"
    / "Qanun"
    / "Qanun.exe"
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_health(base_url: str, proc: subprocess.Popen, timeout: float = 25.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"Qanun.exe exited early with code {proc.returncode}")
        try:
            with urlopen(f"{base_url}/health", timeout=1.0) as resp:
                if resp.status == 200:
                    return
        except (URLError, OSError, TimeoutError):
            time.sleep(0.25)
    raise AssertionError(f"Timed out waiting for {base_url}/health")


def _stop_process(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            proc.wait(timeout=8)
        else:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def _wait_ui(app, predicate, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("Timed out waiting for UI state")


@pytest.mark.skipif(not EXE_PATH.exists(), reason="Qanun.exe not found")
def test_packaged_exe_e2e_multi_role_and_persistence(tmp_path):
    """Launch packaged Qanun.exe server, exercise full multi-role workflow, and verify DB persistence across restart."""
    db_path = tmp_path / "e2e.sqlite3"
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"

    proc = subprocess.Popen(
        [
            str(EXE_PATH),
            "--server",
            "--fresh-demo",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--db",
            str(db_path),
        ],
        cwd=str(EXE_PATH.parent),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_health(base_url, proc)

        mgr = Client(base_url)
        mgr.login("admin", "admin123")
        profiles = mgr.call("profiles.list")
        profile_id = profiles[0]["profile_id"]
        loc_id = mgr.call(
            "locations.create",
            name="قفسه-E2E",
            kind="shelf",
            description="قفسه تست سرتاسری",
            profile_ids=[profile_id],
        )
        drug_id = mgr.call(
            "drugs.create",
            data={
                "drug_code": "E2E-AZM-500",
                "barcode": "6260000099991",
                "brand_name": "آزیترومایسین E2E",
                "generic_name": "Azithromycin",
                "manufacturer": "E2E Pharma",
                "dose": "500mg",
                "form": "قرص",
                "category": "prescription",
                "storage_profile_id": profile_id,
                "official_price": 95000,
                "min_stock": 5,
                "max_purchase_qty": 10,
                "is_active": 1,
            },
        )

        wh = Client(base_url)
        wh.login("warehouse", "store123")
        future_exp = (date.today() + timedelta(days=180)).isoformat()
        wh.call(
            "stock.receive",
            drug_id=drug_id,
            lot_number="B-E2E-01",
            expiry_date=future_exp,
            quantity=20,
            purchase_price=60000,
            supplier="پخش E2E",
            shelf_id=loc_id,
        )

        ph = Client(base_url)
        ph.login("pharmacist", "pharma123")
        found = ph.call("drugs.list", query="6260000099991")
        assert any(d["drug_code"] == "E2E-AZM-500" and d["sellable_stock"] == 20 for d in found)

        sale = ph.call(
            "sales.commit",
            items=[{"drug_id": drug_id, "quantity": 3, "prescription_no": "RX-E2E-77"}],
            national_id="0099887766",
        )
        assert sale["total"] == 285000

        pt = Client(base_url)
        pt.patient_login("0099887766")
        pt_invoices = pt.call("sales.invoices")
        assert any(inv["invoice_no"] == sale["invoice_no"] for inv in pt_invoices)
        with pytest.raises(QanunError):
            pt.call("drugs.list", query="E2E")

        backup = mgr.call("backup.export")
        assert backup["filename"].endswith(".sqlite3") and len(backup["data"]) > 100
    finally:
        _stop_process(proc)

    # Restart packaged EXE without --fresh-demo and verify persistence
    port2 = _free_port()
    base_url2 = f"http://127.0.0.1:{port2}"
    proc2 = subprocess.Popen(
        [
            str(EXE_PATH),
            "--server",
            "--host",
            "127.0.0.1",
            "--port",
            str(port2),
            "--db",
            str(db_path),
        ],
        cwd=str(EXE_PATH.parent),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        _wait_health(base_url2, proc2)
        mgr2 = Client(base_url2)
        mgr2.login("admin", "admin123")
        persisted = mgr2.call("drugs.list", query="E2E-AZM-500")
        assert len(persisted) == 1
        assert persisted[0]["sellable_stock"] == 17
    finally:
        _stop_process(proc2)


def test_qt_ui_e2e_login_and_role_views(tmp_path):
    """Boot MainWindow against a live Server in offscreen Qt and verify staff/patient sessions."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from ui import MainWindow
    from ui_theme import STYLE, install_theme

    app = QApplication.instance() or QApplication([])
    install_theme(app)
    app.setStyleSheet(STYLE)
    app.setLayoutDirection(Qt.RightToLeft)

    srv = Server(tmp_path / "ui_e2e.sqlite3", host="127.0.0.1", port=0, demo=True).start()
    try:
        base_url = f"http://127.0.0.1:{srv.port}"
        win = MainWindow(Client(base_url))
        try:
            win.show()
            app.processEvents()
            assert win.stack.currentIndex() == 0

            # Sign in as manager through the login inputs
            win.login.address.setText(base_url)
            win.login.tabs.setCurrentIndex(0)
            win.login.username.setText("admin")
            win.login.password.setText("admin123")
            win.login.submit()
            _wait_ui(app, lambda: win.stack.currentIndex() == 1)
            assert win.user["role"] == "manager"

            # Sign out and sign in as patient
            win.logout()
            _wait_ui(app, lambda: win.stack.currentIndex() == 0)

            win.login.tabs.setCurrentIndex(1)
            win.login.national_id.setText("0012345678")
            win.login.submit()
            _wait_ui(app, lambda: win.stack.currentIndex() == 1)
            assert win.user["role"] == "patient"
        finally:
            win.timer.stop()
            win.close()
            win.deleteLater()
            app.processEvents()
    finally:
        srv.stop()
