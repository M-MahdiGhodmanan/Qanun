"""Quantitative Accuracy tests (Ch19, Ch20, Ch23) for Qanun-GitHub."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest

from client import Client
from service import QanunError


def _future_day(days):
    return (date.today() + timedelta(days=days)).isoformat()


def _new_drug(service, manager, code, barcode, price=50_000, min_stock=5):
    profile_id = service.profiles_list(manager)[0]["profile_id"]
    drug_id = service.drugs_create(
        manager,
        {
            "drug_code": code,
            "barcode": barcode,
            "brand_name": f"دارو {code}",
            "generic_name": f"Generic-{code}",
            "manufacturer": "داروسازی دقیق",
            "dose": "100mg",
            "form": "قرص",
            "category": "OTC",
            "storage_profile_id": profile_id,
            "official_price": price,
            "min_stock": min_stock,
        },
    )
    shelf_id = service.locations_suggest(manager, drug_id)[0]["location_id"]
    return drug_id, shelf_id


def test_invoice_calculation_and_historical_price_lock(service, manager, warehouse, pharmacist):
    """TC-ACC-01: Multi-batch & multi-item invoice calculation accuracy (unit_price * qty, zero tax, historical price-lock after drugs_set_price)."""
    d1, shelf = _new_drug(service, manager, "ACC-01A", "626100000001", price=40_000)
    d2, _ = _new_drug(service, manager, "ACC-01B", "626100000002", price=75_000)

    service.stock_receive(warehouse, d1, "L1-A", _future_day(20), 3, 20_000, "تأمین", shelf)
    service.stock_receive(warehouse, d1, "L1-B", _future_day(50), 5, 21_000, "تأمین", shelf)
    service.stock_receive(warehouse, d2, "L2-A", _future_day(40), 4, 40_000, "تأمین", shelf)

    # 5 units of d1 splits across L1-A (3) and L1-B (2); plus 2 units of d2.
    sale = service.sales_commit(
        pharmacist,
        [{"drug_id": d1, "quantity": 5}, {"drug_id": d2, "quantity": 2}],
    )
    assert len(sale["lines"]) == 3
    expected_total = 5 * 40_000 + 2 * 75_000
    assert sale["total"] == expected_total
    assert sum(l["quantity"] * l["unit_sale_price"] for l in sale["lines"]) == expected_total

    # Change prices afterwards; historical invoice must remain locked at original prices.
    service.drugs_set_price(manager, d1, 90_000)
    service.drugs_set_price(manager, d2, 120_000)

    detail = service.sales_detail(pharmacist, sale["invoice_no"])
    assert detail["total"] == expected_total
    assert sum(l["quantity"] * l["unit_sale_price"] for l in detail["lines"]) == expected_total

    new_quote = service.sales_quote(pharmacist, [{"drug_id": d1, "quantity": 1}])
    assert new_quote["total"] == 90_000


def test_stock_conservation_invariant_across_lifecycle(service, manager, warehouse, pharmacist):
    """TC-ACC-02: Stock conservation invariant (received - sold - non_sale_exits + sound_returns - approved_waste == sellable_stock) across full lifecycle."""
    drug_id, shelf = _new_drug(service, manager, "ACC-02", "626100000003", price=30_000)

    r1 = service.stock_receive(warehouse, drug_id, "CON-1", _future_day(30), 30, 15_000, "پخش", shelf)["receipt_id"]
    r2 = service.stock_receive(warehouse, drug_id, "CON-2", _future_day(90), 20, 16_000, "پخش", shelf)["receipt_id"]
    received = 30 + 20

    sale = service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 12}])
    sold = 12

    service.stock_exit(warehouse, receipt_id=r2, quantity=5, reason="مصرف بخش")
    non_sale_exits = 5

    line_id = service.sales_detail(pharmacist, sale["invoice_no"])["lines"][0]["line_id"]
    ret_sound = service.returns_create(pharmacist, line_id, 4, "sound", reason="سالم")
    assert ret_sound["outcome"] == "restock"
    sound_returns = 4

    # Damaged return routes to waste without increasing sellable_stock.
    ret_dmg = service.returns_create(pharmacist, line_id, 2, "damaged", reason="آسیب")
    assert ret_dmg["outcome"] == "waste"

    # Pending waste request does not deduct until finalized.
    service.waste_request(pharmacist, r1, 3, "بسته پاره")
    pending = next(w for w in service.waste_list(manager) if w["status"] == "pending" and w["reason"] == "بسته پاره")
    service.waste_finalize(manager, pending["waste_id"])
    service.waste_create(manager, r2, 2, "آسیب مستقیم")
    approved_waste = 3 + 2

    expected = received - sold - non_sale_exits + sound_returns - approved_waste
    assert expected == 32

    drug_row = next(d for d in service.drugs_list(pharmacist, "ACC-02") if d["drug_id"] == drug_id)
    assert drug_row["sellable_stock"] == expected
    assert sum(b["physical_qty"] for b in service.stock_batches(pharmacist, drug_id)) == expected


def test_report_reconciliation_accuracy(service, manager, warehouse, pharmacist, database):
    """TC-ACC-03: Report reconciliation accuracy (reports_intake, reports_sales, reports_returns, reports_waste, reports_stock match exact transaction totals)."""
    intake_rows = service.reports_intake(warehouse, "2000-01-01", "2099-12-31")
    sales_rows = service.reports_sales(pharmacist, "2000-01-01", "2099-12-31")
    return_rows = service.reports_returns(pharmacist, "2000-01-01", "2099-12-31")
    waste_rows = service.reports_waste(pharmacist, "2000-01-01", "2099-12-31")
    stock_rows = service.reports_stock(warehouse)

    with database.read() as conn:
        db_intake = conn.execute("SELECT COALESCE(SUM(received_qty), 0) FROM batches").fetchone()[0]
        db_sales = conn.execute(
            "SELECT COALESCE(SUM(quantity * unit_sale_price), 0) FROM invoice_lines"
        ).fetchone()[0]
        db_returns = conn.execute("SELECT COALESCE(SUM(quantity), 0) FROM customer_returns").fetchone()[0]
        db_waste = conn.execute(
            "SELECT COALESCE(SUM(quantity), 0) FROM waste_records WHERE status='final'"
        ).fetchone()[0]
        db_stock = conn.execute("SELECT COALESCE(SUM(physical_qty), 0) FROM batch_balances").fetchone()[0]

    assert sum(r["received_qty"] for r in intake_rows) == db_intake
    assert sum(r["subtotal"] for r in sales_rows) == db_sales
    assert sum(r["quantity"] for r in return_rows) == db_returns
    assert sum(r["quantity"] for r in waste_rows if r["status"] == "final") == db_waste
    assert sum(r["physical_qty"] for r in stock_rows) == db_stock
    assert service.dashboard(manager)["units"] == db_stock


def test_exact_days_left_and_fefo_tie_breaking_accuracy(service, manager, warehouse, pharmacist):
    """TC-ACC-04: Exact days_left integer & FEFO tie-breaking accuracy."""
    drug_id, shelf = _new_drug(service, manager, "ACC-04", "626100000004", price=25_000)

    r_a = service.stock_receive(warehouse, drug_id, "TIE-A", _future_day(10), 4, 10_000, "پخش", shelf)["receipt_id"]
    r_b = service.stock_receive(warehouse, drug_id, "TIE-B", _future_day(10), 6, 10_000, "پخش", shelf)["receipt_id"]
    r_c = service.stock_receive(warehouse, drug_id, "FAR-C", _future_day(45), 8, 10_000, "پخش", shelf)["receipt_id"]

    batches = service.stock_batches(pharmacist, drug_id)
    assert [b["days_left"] for b in batches] == [10, 10, 45]
    assert [b["receipt_id"] for b in batches] == [r_a, r_b, r_c]

    expiring = [r for r in service.reports_expiring(warehouse, days=60) if r["lot_number"] in ("TIE-A", "TIE-B", "FAR-C")]
    assert [r["days_left"] for r in expiring] == [10, 10, 45]

    # Selling 7 units must consume all 4 from TIE-A first, then 3 from TIE-B, leaving FAR-C untouched.
    sale = service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 7}])
    assert [(l["receipt_id"], l["quantity"]) for l in sale["lines"]] == [(r_a, 4), (r_b, 3)]


def test_backup_export_import_data_fidelity(service, manager, warehouse, pharmacist):
    """TC-ACC-05: Backup export/import data fidelity (all counts, prices, invoices, audit_events preserved identically)."""
    drug_id, shelf = _new_drug(service, manager, "ACC-05", "626100000005", price=60_000)
    service.stock_receive(warehouse, drug_id, "BKP-1", _future_day(60), 15, 30_000, "پخش", shelf)
    service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 3}])

    snapshot_users = service.users_list(manager)
    snapshot_drugs = service.drugs_list(manager)
    snapshot_invoices = service.sales_invoices(manager, "2000-01-01", "2099-12-31")
    snapshot_audit = service.audit_list(manager)
    snapshot_dash = service.dashboard(manager)

    exported = service.backup_export(manager)

    # Mutate database after backup.
    service.users_create(manager, "mutated_u", "Pass1234", "کاربر تغییر", "pharmacist")
    service.drugs_set_price(manager, drug_id, 99_000)
    service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 5}])

    service.backup_import(manager, exported["data"])

    assert service.users_list(manager) == snapshot_users
    assert service.drugs_list(manager) == snapshot_drugs
    assert service.sales_invoices(manager, "2000-01-01", "2099-12-31") == snapshot_invoices
    assert service.audit_list(manager) == snapshot_audit
    assert service.dashboard(manager) == snapshot_dash


def test_concurrency_accuracy_under_six_simultaneous_http_clients(server):
    """TC-ACC-06: Concurrency accuracy under 6 simultaneous HTTP clients (exact final balance, zero oversell)."""
    mgr = Client(f"http://127.0.0.1:{server.port}")
    mgr.admin_login("admin", "admin123")
    profile_id = mgr.call("profiles.list")[0]["profile_id"]
    drug_id = mgr.call(
        "drugs.create",
        data={
            "drug_code": "ACC-06",
            "barcode": "626100000006",
            "brand_name": "دارو همزمانی",
            "generic_name": "Concurrent",
            "manufacturer": "نمونه",
            "dose": "50mg",
            "form": "قرص",
            "category": "OTC",
            "storage_profile_id": profile_id,
            "official_price": 10_000,
            "min_stock": 1,
        },
    )
    shelf_id = mgr.call("locations.suggest", drug_id=drug_id)[0]["location_id"]
    keeper = Client(f"http://127.0.0.1:{server.port}")
    keeper.login("warehouse", "store123")
    keeper.call(
        "stock.receive",
        drug_id=drug_id,
        lot_number="CONC-1",
        expiry_date=_future_day(90),
        quantity=20,
        purchase_price=5_000,
        supplier="پخش",
        shelf_id=shelf_id,
    )

    def attempt_buy(_):
        c = Client(f"http://127.0.0.1:{server.port}")
        c.login("pharmacist", "pharma123")
        try:
            res = c.call("sales.commit", items=[{"drug_id": drug_id, "quantity": 5}])
            return ("ok", res["total"])
        except QanunError:
            return ("err", 0)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(attempt_buy, range(6)))

    successes = [r for r in results if r[0] == "ok"]
    failures = [r for r in results if r[0] == "err"]
    assert len(successes) == 4
    assert len(failures) == 2
    assert sum(r[1] for r in successes) == 20 * 10_000

    final_drug = next(r for r in mgr.call("drugs.list", query="ACC-06"))
    assert final_drug["sellable_stock"] == 0
