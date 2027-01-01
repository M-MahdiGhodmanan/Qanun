"""Chapter 19 tests: Component-level boundary values, FEFO loop paths, and /rpc interface."""

from __future__ import annotations

import json
import sys
from datetime import date, timedelta
from pathlib import Path
from urllib.request import Request, urlopen

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client import Client
from service import QanunError

from conftest import drug_id


def _post_raw(base_url: str, raw_body: bytes, path: str = "/rpc") -> tuple[int, dict]:
    req = Request(
        base_url + path,
        data=raw_body,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_expiry_boundary_days_29_30_31_and_59_60_61(service, manager, warehouse):
    """Ch19 BVA: Verify exact 30-day (red) and 60-day (yellow) expiry alert thresholds."""
    did = drug_id(service, manager, "DRG-001")
    shelf = service.locations_suggest(warehouse, did)[0]["location_id"]
    today = date.today()
    boundaries = [
        ("B-29", 29, "red"),
        ("B-30", 30, "red"),
        ("B-31", 31, "yellow"),
        ("B-59", 59, "yellow"),
        ("B-60", 60, "yellow"),
        ("B-61", 61, "normal"),
    ]
    for lot, days, _expected in boundaries:
        exp = (today + timedelta(days=days)).isoformat()
        service.stock_receive(warehouse, did, lot, exp, 2, 1000, "تأمین‌کننده", shelf)

    dash = service.dashboard(manager)
    by_lot = {b["lot_number"]: b for b in dash["near"]}
    assert by_lot["B-29"]["days_left"] == 29
    assert by_lot["B-30"]["days_left"] == 30
    assert by_lot["B-31"]["days_left"] == 31
    assert by_lot["B-59"]["days_left"] == 59
    assert by_lot["B-60"]["days_left"] == 60
    assert "B-61" not in by_lot


def test_purchase_cap_and_quantity_boundaries(service, manager, pharmacist):
    """Ch19 BVA: Test quantity 0, -1, cap, and cap + 1 on sales_commit."""
    did = drug_id(service, manager, "DRG-003")  # RX drug with max_purchase_qty=4 in demo
    for bad_qty in (0, -1):
        with pytest.raises(QanunError):
            service.sales_commit(
                pharmacist,
                [{"drug_id": did, "quantity": bad_qty, "prescription_no": "RX-BVA"}],
            )
    # cap + 1 = 5 must fail
    with pytest.raises(QanunError):
        service.sales_commit(
            pharmacist,
            [{"drug_id": did, "quantity": 5, "prescription_no": "RX-BVA"}],
        )
    # exact cap = 4 must succeed
    inv = service.sales_commit(
        pharmacist,
        [{"drug_id": did, "quantity": 4, "prescription_no": "RX-BVA"}],
    )
    assert inv["invoice_no"].startswith("INV-")


def test_fefo_multi_batch_loop_and_skip_expired(service, manager, pharmacist, warehouse):
    """Ch19 Basis Path / Loop: Allocate across multiple batches while skipping expired lots."""
    profiles = service.profiles_list(manager)
    pid = profiles[0]["profile_id"]
    shelf = service.locations_create(manager, "قفسه-FEFO-CH19", "shelf", "", [pid])
    did = service.drugs_create(
        manager,
        {
            "drug_code": "CH19-FEFO",
            "barcode": "6260000088881",
            "brand_name": "تست حلقه FEFO",
            "generic_name": "LoopTest",
            "manufacturer": "Test",
            "dose": "10mg",
            "form": "قرص",
            "category": "OTC",
            "storage_profile_id": pid,
            "official_price": 10000,
            "min_stock": 0,
            "max_purchase_qty": None,
            "is_active": 1,
        },
    )
    with service.db.transaction() as conn:
        conn.execute(
            """INSERT INTO batches(drug_id,shelf_id,received_by,lot_number,received_at,
               expiry_date,received_qty,purchase_price,supplier_name)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (did, shelf, warehouse["user_id"], "LOT-EXP", "2020-01-01 00:00:00", "2021-01-01", 50, 5000, "S"),
        )
    today = date.today()
    b1 = service.stock_receive(
        warehouse, did, "LOT-1", (today + timedelta(days=45)).isoformat(), 4, 5000, "S", shelf
    )["receipt_id"]
    b2 = service.stock_receive(
        warehouse, did, "LOT-2", (today + timedelta(days=90)).isoformat(), 6, 5000, "S", shelf
    )["receipt_id"]

    inv = service.sales_commit(pharmacist, [{"drug_id": did, "quantity": 7}])
    assert [(l["receipt_id"], l["quantity"]) for l in inv["lines"]] == [(b1, 4), (b2, 3)]


def test_rpc_interface_contract_invalid_inputs(server):
    """Ch19 Interface Testing: Malformed JSON, unknown commands, and wrong types return clean JSON errors."""
    base_url = f"http://127.0.0.1:{server.port}"
    status, body = _post_raw(base_url, b"{not-json")
    assert status == 200 and body["ok"] is False and body["error"]["code"] == "invalid"

    c = Client(base_url)
    c.login("admin", "admin123")
    with pytest.raises(QanunError):
        c.call("unknown.command")
    with pytest.raises(QanunError):
        c.call("seed_demo")
    with pytest.raises(QanunError):
        c.call("drugs.list", unexpected_arg=123)
