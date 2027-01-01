"""Chapter 20 tests: Security, Recovery, Immutability, and Multi-Client Concurrency."""

from __future__ import annotations

import sqlite3
import sys
import threading
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client import Client
from service import QanunError


def test_security_tampered_or_expired_token_and_audit_immutability(server):
    """Ch20 Security: Reject tampered tokens, unauthenticated RPC, and audit_events tampering."""
    base_url = f"http://127.0.0.1:{server.port}"
    unauth = Client(base_url)
    with pytest.raises(QanunError):
        unauth.call("drugs.list", query="")

    unauth.token = "tampered-invalid-token"
    with pytest.raises(QanunError):
        unauth.call("auth.me")

    # Patient cannot access inventory, audit, or backup
    pt = Client(base_url)
    pt.patient_login("0012345678")
    for forbidden_cmd in ("drugs.list", "audit.list", "backup.export", "users.list"):
        with pytest.raises(QanunError):
            pt.call(forbidden_cmd)


def test_database_audit_trigger_blocks_update_and_delete(service, manager):
    """Ch20 Security: Database triggers must forbid updating or deleting audit_events."""
    with pytest.raises(sqlite3.IntegrityError):
        with service.db.transaction() as conn:
            conn.execute("DELETE FROM audit_events")
    with pytest.raises(sqlite3.IntegrityError):
        with service.db.transaction() as conn:
            conn.execute("UPDATE audit_events SET description='tampered'")


def test_recovery_corrupt_backup_leaves_db_intact_and_import_invalidates_sessions(server, tmp_path):
    """Ch20 Recovery: Corrupt backup import must fail safely without corrupting active data."""
    base_url = f"http://127.0.0.1:{server.port}"
    mgr = Client(base_url)
    mgr.login("admin", "admin123")
    before = mgr.call("drugs.list", query="")

    with pytest.raises(QanunError):
        mgr.call("backup.import", data="not-valid-base64-sqlite!!!")

    after = mgr.call("drugs.list", query="")
    assert len(after) == len(before)

    # Valid export -> import invalidates other active sessions
    ph = Client(base_url)
    ph.login("pharmacist", "pharma123")
    exported = mgr.call("backup.export")
    mgr.call("backup.import", data=exported["data"])
    with pytest.raises(QanunError):
        ph.call("auth.me")


def test_concurrency_stress_multi_client_sales_and_reads(server):
    """Ch20 Stress/Concurrency: 8 concurrent clients selling and reading must not corrupt stock."""
    base_url = f"http://127.0.0.1:{server.port}"
    mgr = Client(base_url)
    mgr.login("admin", "admin123")
    profiles = mgr.call("profiles.list")
    pid = profiles[0]["profile_id"]
    shelf = mgr.call("locations.create", name="قفسه-تنش", kind="shelf", description="", profile_ids=[pid])
    did = mgr.call(
        "drugs.create",
        data={
            "drug_code": "STRESS-01",
            "barcode": "6260000088882",
            "brand_name": "تست هم‌زمانی",
            "generic_name": "Stress",
            "manufacturer": "Test",
            "dose": "1mg",
            "form": "قرص",
            "category": "OTC",
            "storage_profile_id": pid,
            "official_price": 5000,
            "min_stock": 0,
            "max_purchase_qty": None,
            "is_active": 1,
        },
    )
    wh = Client(base_url)
    wh.login("warehouse", "store123")
    wh.call(
        "stock.receive",
        drug_id=did,
        lot_number="LOT-STRESS",
        expiry_date=(date.today() + timedelta(days=120)).isoformat(),
        quantity=5,
        purchase_price=2000,
        supplier="S",
        shelf_id=shelf,
    )

    barrier = threading.Barrier(8)
    successes = []
    errors = []
    lock = threading.Lock()

    def worker(idx: int):
        c = Client(base_url)
        c.login("pharmacist", "pharma123")
        barrier.wait(timeout=10)
        try:
            c.call("sales.commit", items=[{"drug_id": did, "quantity": 1}])
            with lock:
                successes.append(idx)
        except QanunError as exc:
            with lock:
                errors.append(str(exc))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert len(successes) == 5
    assert len(errors) == 3
    final_drug = [d for d in mgr.call("drugs.list", query="STRESS-01") if d["drug_code"] == "STRESS-01"][0]
    assert final_drug["sellable_stock"] == 0
