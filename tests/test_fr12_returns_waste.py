"""Strict TDD pytest suite for FR-12 (Customer Returns & Waste/Damage)."""

from datetime import date, timedelta

import pytest

from client import Client
from service import PermissionDenied, QanunError


def future_date(days=90):
    return (date.today() + timedelta(days=days)).isoformat()


def past_date(days=2):
    return (date.today() - timedelta(days=days)).isoformat()


def setup_sold_line(service, manager, pharmacist, warehouse, *, code="RET-001", barcode="6260999000111"):
    profile_id = service.profiles_list(manager)[0]["profile_id"]
    drug_id = service.drugs_create(
        manager,
        {
            "drug_code": code,
            "barcode": barcode,
            "brand_name": "سفالکسین تست",
            "generic_name": "Cephalexin",
            "manufacturer": "داروسازی نمونه",
            "dose": "500 mg",
            "form": "کپسول",
            "category": "OTC",
            "storage_profile_id": profile_id,
            "official_price": 40_000,
            "min_stock": 2,
        },
    )
    shelf_id = service.locations_suggest(warehouse, drug_id)[0]["location_id"]
    receipt = service.stock_receive(
        warehouse, drug_id, "LOT-R1", future_date(90), 10, 20_000, "پخش نمونه", shelf_id
    )
    invoice = service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 5}])
    detail = service.sales_detail(pharmacist, invoice["invoice_no"])
    line_id = detail["lines"][0]["line_id"]
    return drug_id, receipt["receipt_id"], line_id


def test_sound_unexpired_return_restores_same_batch(service, manager, pharmacist, warehouse):
    """FR-12: Intact/sound return from an unexpired batch restores quantity to the same batch."""
    drug_id, receipt_id, line_id = setup_sold_line(service, manager, pharmacist, warehouse)

    # Storekeeper cannot record customer returns
    with pytest.raises(PermissionDenied):
        service.returns_create(warehouse, line_id, 1, "sound", "عدم نیاز")

    # Invalid condition or over-return rejected
    with pytest.raises(QanunError):
        service.returns_create(pharmacist, line_id, 1, "broken", "توضیح")
    with pytest.raises(QanunError):
        service.returns_create(pharmacist, line_id, 6, "sound", "بیش از فروش")

    res = service.returns_create(pharmacist, line_id, 2, "sound", "عدم نیاز بیمار")
    assert res["outcome"] == "restock"

    # Stock restored to the same batch (10 - 5 + 2 = 7)
    batches = service.stock_batches(pharmacist, drug_id)
    assert len(batches) == 1
    assert batches[0]["receipt_id"] == receipt_id
    assert batches[0]["physical_qty"] == 7
    assert [w for w in service.reports_waste(manager) if w["brand_name"] == "سفالکسین تست"] == []


def test_damaged_or_expired_return_routes_to_waste(service, manager, pharmacist, warehouse):
    """FR-12: Damaged return or return of an expired batch records waste instead of restocking."""
    drug_id, receipt_id, line_id = setup_sold_line(
        service, manager, pharmacist, warehouse, code="RET-002", barcode="6260999000222"
    )

    # Waste-bound return requires mandatory reason
    with pytest.raises(QanunError):
        service.returns_create(pharmacist, line_id, 1, "damaged", "")

    # Case 1: Damaged return -> waste, does not restore batch stock
    r1 = service.returns_create(pharmacist, line_id, 1, "damaged", "بسته‌بندی آسیب‌دیده")
    assert r1["outcome"] == "waste"
    assert service.stock_batches(pharmacist, drug_id)[0]["physical_qty"] == 5

    # Case 2: Sound return after batch expiry -> waste, does not restore batch stock
    # (Insert a historical batch + sale before expiry, since intake rows are immutable)
    shelf_id = service.locations_suggest(warehouse, drug_id)[0]["location_id"]
    with service.db.transaction() as conn:
        expired_rid = conn.execute(
            """INSERT INTO batches(drug_id,shelf_id,received_by,lot_number,received_at,expiry_date,
               received_qty,purchase_price,supplier_name) VALUES (?,?,?,?,?,?,?,?,?)""",
            (drug_id, shelf_id, warehouse["user_id"], "LOT-OLD", "2020-01-01 00:00:00",
             past_date(1), 5, 20_000, "پخش قدیم"),
        ).lastrowid
        conn.execute(
            "INSERT INTO sales_invoices(invoice_no,issued_at,issued_by) VALUES (?,?,?)",
            ("INV-20200101-0001", "2020-01-01 12:00:00", pharmacist["user_id"]),
        )
        expired_line_id = conn.execute(
            """INSERT INTO invoice_lines(invoice_no,receipt_id,shelf_at_sale_id,quantity,
               unit_sale_price,prescription_no,selection_mode) VALUES (?,?,?,?,?,?,?)""",
            ("INV-20200101-0001", expired_rid, shelf_id, 2, 40_000, None, "FEFO"),
        ).lastrowid
    r2 = service.returns_create(pharmacist, expired_line_id, 1, "sound", "تاریخ انقضا گذشته")
    assert r2["outcome"] == "waste"
    batches_by_id = {b["receipt_id"]: b["physical_qty"] for b in service.stock_batches(pharmacist, drug_id)}
    assert batches_by_id[expired_rid] == 3

    waste_rows = [w for w in service.reports_waste(manager) if w["brand_name"] == "سفالکسین تست"]
    assert sum(w["quantity"] for w in waste_rows) == 2
    assert {w["reason"] for w in waste_rows} == {"بسته‌بندی آسیب‌دیده", "تاریخ انقضا گذشته"}


def test_waste_create_and_request_finalize_require_reason_and_appear_in_reports(
    service, manager, pharmacist, warehouse
):
    """FR-12: Recording waste requires a mandatory reason, deducts stock, and appears in reports_waste."""
    drug_id, receipt_id, _ = setup_sold_line(
        service, manager, pharmacist, warehouse, code="RET-003", barcode="6260999000333"
    )

    # Mandatory reason & quantity bounds on waste_create and waste_request
    for bad_reason in ("", "   ", None):
        with pytest.raises(QanunError):
            service.waste_create(manager, receipt_id, 1, bad_reason)
        with pytest.raises(QanunError):
            service.waste_request(pharmacist, receipt_id, 1, bad_reason)

    with pytest.raises(QanunError):
        service.waste_create(manager, receipt_id, 6, "بیش از موجودی")

    # Pharmacist cannot call waste_create directly
    with pytest.raises(PermissionDenied):
        service.waste_create(pharmacist, receipt_id, 1, "شکستگی")

    # Pharmacist requests waste -> pending until Manager finalizes
    service.waste_request(pharmacist, receipt_id, 2, "آسیب‌دیدگی در قفسه")
    pending = [
        w for w in service.waste_list(manager)
        if w["status"] == "pending" and w["brand_name"] == "سفالکسین تست"
    ]
    assert len(pending) == 1
    assert service.stock_batches(manager, drug_id)[0]["physical_qty"] == 5

    service.waste_finalize(manager, pending[0]["waste_id"])
    assert service.stock_batches(manager, drug_id)[0]["physical_qty"] == 3

    # Manager direct waste_create deducts immediately
    service.waste_create(manager, receipt_id, 1, "منقضی‌شده در انبار")
    assert service.stock_batches(manager, drug_id)[0]["physical_qty"] == 2

    report = [w for w in service.reports_waste(manager) if w["brand_name"] == "سفالکسین تست"]
    assert len(report) == 2
    assert sum(w["quantity"] for w in report) == 3
    assert {w["reason"] for w in report} == {"آسیب‌دیدگی در قفسه", "منقضی‌شده در انبار"}


def test_http_client_returns_and_waste_end_to_end(server):
    """FR-12: HTTP Client supports `returns.create`, `waste.create`, and `reports.waste`."""
    mgr = Client(f"http://127.0.0.1:{server.port}")
    mgr.admin_login("admin", "admin123")
    pharm = Client(f"http://127.0.0.1:{server.port}")
    pharm.login("pharmacist", "pharma123")
    keep = Client(f"http://127.0.0.1:{server.port}")
    keep.login("warehouse", "store123")

    profile_id = mgr.call("profiles.list")[0]["profile_id"]
    drug_id = mgr.call(
        "drugs.create",
        data={
            "drug_code": "HTTP-RET-1",
            "barcode": "6260999000444",
            "brand_name": "داروی مرجوعی HTTP",
            "generic_name": "Return Drug",
            "manufacturer": "تولیدکننده",
            "dose": "250 mg",
            "form": "قرص",
            "category": "OTC",
            "storage_profile_id": profile_id,
            "official_price": 15_000,
            "min_stock": 1,
        },
    )
    shelf_id = keep.call("locations.suggest", drug_id=drug_id)[0]["location_id"]
    receipt = keep.call(
        "stock.receive",
        drug_id=drug_id,
        lot_number="LOT-HR1",
        expiry_date=future_date(90),
        quantity=10,
        purchase_price=7_000,
        supplier="تأمین‌کننده",
        shelf_id=shelf_id,
    )
    invoice = pharm.call("sales.commit", items=[{"drug_id": drug_id, "quantity": 4}])
    line_id = pharm.call("sales.detail", invoice_no=invoice["invoice_no"])["lines"][0]["line_id"]

    # Sound unexpired return restores batch stock (10 - 4 + 2 = 8)
    ret_sound = pharm.call("returns.create", line_id=line_id, quantity=2, item_condition="sound")
    assert ret_sound["outcome"] == "restock"
    assert pharm.call("drugs.list", query="6260999000444")[0]["sellable_stock"] == 8

    # Damaged return routes to waste and appears in reports.waste
    ret_dmg = pharm.call(
        "returns.create",
        line_id=line_id,
        quantity=1,
        item_condition="damaged",
        reason="پاره شدن بلیستر",
    )
    assert ret_dmg["outcome"] == "waste"

    # Direct waste.create via manager HTTP client
    mgr.call(
        "waste.create",
        receipt_id=receipt["receipt_id"],
        quantity=1,
        reason="شکستگی شیشه",
    )
    assert mgr.call("drugs.list", query="6260999000444")[0]["sellable_stock"] == 7

    waste_report = pharm.call("reports.waste")
    assert {w["reason"] for w in waste_report} >= {"پاره شدن بلیستر", "شکستگی شیشه"}
