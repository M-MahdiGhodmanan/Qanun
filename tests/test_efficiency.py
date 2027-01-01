"""Efficiency tests for Qanun (NFR-03: operations under 2 seconds)."""
import time

from client import Client

from conftest import drug_id

LIMIT_MS = 2000


def best_ms(func, repeats=5):
    best = None
    result = None
    for _ in range(repeats):
        start = time.perf_counter()
        result = func()
        elapsed = (time.perf_counter() - start) * 1000
        best = elapsed if best is None or elapsed < best else best
    return result, best


def test_eff01_search_under_two_seconds(service, pharmacist):
    rows, ms = best_ms(lambda: service.drugs_list(pharmacist, ""))
    assert rows
    assert ms < LIMIT_MS


def test_eff02_dashboard_under_two_seconds(service, pharmacist):
    _, ms = best_ms(lambda: service.dashboard(pharmacist))
    assert ms < LIMIT_MS


def test_eff03_sales_quote_under_two_seconds(service, pharmacist):
    drug = drug_id(service, pharmacist, "DRG-001")
    quote, ms = best_ms(lambda: service.sales_quote(pharmacist, [{"drug_id": drug, "quantity": 1}]))
    assert quote["ok"]
    assert ms < LIMIT_MS


def test_eff04_sales_commit_under_two_seconds(service, pharmacist):
    drug = drug_id(service, pharmacist, "DRG-001")
    invoice, ms = best_ms(lambda: service.sales_commit(pharmacist, [{"drug_id": drug, "quantity": 1}]), repeats=3)
    assert invoice["invoice_no"].startswith("INV-")
    assert ms < LIMIT_MS


def test_eff05_fefo_query_uses_index(database):
    with database.read() as conn:
        rows = conn.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM batches WHERE drug_id=? "
            "ORDER BY expiry_date, received_at, receipt_id",
            (1,),
        ).fetchall()
    plan = " ".join(str(dict(row).get("detail", "")) for row in rows)
    assert "batches_fefo" in plan or "USING INDEX" in plan.upper()


def test_eff06_revision_poll_is_cheap(service):
    _, ms = best_ms(lambda: service.db.revision(), repeats=20)
    assert ms < 50


def test_eff07_search_at_scale_under_two_seconds(service, pharmacist, warehouse):
    with service.db.transaction() as conn:
        row = conn.execute(
            "SELECT lp.profile_id, lp.location_id FROM location_profiles lp "
            "JOIN storage_locations sl ON sl.location_id = lp.location_id "
            "AND sl.kind = 'shelf' LIMIT 1"
        ).fetchone()
        profile_id, shelf_id = row[0], row[1]
        keeper = warehouse["user_id"]
        for i in range(500):
            cursor = conn.execute(
                "INSERT INTO drugs(drug_code, barcode, brand_name, generic_name, manufacturer, "
                "dose, form, category, storage_profile_id, official_price, min_stock, is_active) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'OTC', ?, 1000, 0, 1)",
                (f"PERF-{i:04d}", f"PERFBC{i:013d}", f"PerfDrug{i}", f"Generic{i}",
                 "PerfCo", "1", "tablet", profile_id),
            )
            new_drug = cursor.lastrowid
            for j in range(4):
                conn.execute(
                    "INSERT INTO batches(drug_id, shelf_id, received_by, lot_number, received_at, "
                    "expiry_date, received_qty, purchase_price, supplier_name) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (new_drug, shelf_id, keeper, f"L{i}-{j}", "2026-01-01 00:00:00",
                     "2029-01-01", 10, 500, "PerfSupplier"),
                )
    rows, ms = best_ms(lambda: service.drugs_list(pharmacist, "PerfDrug499"))
    assert any(row["drug_code"] == "PERF-0499" for row in rows)
    assert ms < LIMIT_MS


def test_eff08_http_health_and_rpc_under_two_seconds(server):
    client = Client(f"http://127.0.0.1:{server.port}")
    health, ms = best_ms(lambda: client.health(), repeats=5)
    assert health["ok"] is True
    assert ms < LIMIT_MS
    client.login("pharmacist", "pharma123")
    rows, ms = best_ms(lambda: client.call("drugs.list", query=""), repeats=3)
    assert rows
    assert ms < LIMIT_MS
