import threading
from datetime import date, timedelta

import pytest

from client import Client
from service import PermissionDenied, QanunError

from conftest import drug_id


def expired_batch(service, actor, drug, quantity=1, lot="LOT-EXPIRED"):
    shelf = service.locations_suggest(actor, drug)[0]["location_id"]
    with service.db.transaction() as conn:
        cursor = conn.execute(
            """INSERT INTO batches(drug_id,shelf_id,received_by,lot_number,received_at,expiry_date,
               received_qty,purchase_price,supplier_name) VALUES (?,?,?,?,?,?,?,?,?)""",
            (drug, shelf, actor["user_id"], lot, "2020-01-01 00:00:00", "2020-01-02",
             quantity, 1000, "تأمین‌کننده"))
        return cursor.lastrowid


def test_roles_are_enforced(service, manager, pharmacist, warehouse):
    patient = service.auth_patient("1234567890")
    with pytest.raises(PermissionDenied):
        service.drugs_list(patient)
    with pytest.raises(PermissionDenied):
        service.users_list(pharmacist)
    with pytest.raises(PermissionDenied):
        service.users_list(warehouse)
    with pytest.raises(PermissionDenied):
        service.reports_sales(warehouse)
    with pytest.raises(PermissionDenied):
        service.drugs_set_price(pharmacist, drug_id(service, manager, "DRG-001"), 1_000)
    with pytest.raises(PermissionDenied):
        service.backup_export(pharmacist)
    assert service.users_list(manager)
    assert service.reports_stock(warehouse)


def test_intake_requires_shelf_and_future_expiry(service, manager, warehouse):
    drug = drug_id(service, manager, "DRG-002")
    shelves = service.locations_suggest(warehouse, drug)
    assert shelves
    with pytest.raises(QanunError):
        service.stock_receive(warehouse, drug, "LOT-X", "2020-01-01", 5, 1000, "تأمین‌کننده", shelves[0]["location_id"])
    result = service.stock_receive(warehouse, drug, "LOT-X", "2027-06-01", 5, 1000, "تأمین‌کننده",
                                   shelves[0]["location_id"])
    assert result["receipt_id"]
    result = service.stock_receive(manager, drug, "LOT-Y", "2027-06-01", 5, 1000, "تأمین‌کننده",
                                   shelves[0]["location_id"])
    assert result["receipt_id"]


def test_sale_requires_prescription_and_respects_cap(service, manager, pharmacist, warehouse):
    drug = drug_id(service, manager, "DRG-003")
    with pytest.raises(QanunError):
        service.sales_commit(pharmacist, [{"drug_id": drug, "quantity": 1}])
    with pytest.raises(QanunError):
        service.sales_commit(pharmacist, [{"drug_id": drug, "quantity": 5, "prescription_no": "RX-9"}])
    invoice = service.sales_commit(pharmacist, [{"drug_id": drug, "quantity": 4, "prescription_no": "RX-9"}])
    assert invoice["invoice_no"].startswith("INV-")
    assert invoice["total"] == 4 * 98_000
    shelf = service.locations_suggest(warehouse, drug)[0]["location_id"]
    service.stock_receive(warehouse, drug, "LOT-EXTRA", "2027-08-01", 10, 70_000, "تأمین‌کننده", shelf)
    batches = service.stock_batches(pharmacist, drug)
    with pytest.raises(QanunError):
        service.sales_commit(pharmacist, [
            {"drug_id": drug, "quantity": 3, "prescription_no": "RX-10", "receipt_id": batches[0]["receipt_id"]},
            {"drug_id": drug, "quantity": 2, "prescription_no": "RX-10", "receipt_id": batches[1]["receipt_id"]}])


def test_fefo_and_manual_selection(service, manager, pharmacist):
    drug = drug_id(service, manager, "DRG-001")
    batches = service.stock_batches(pharmacist, drug)
    first = batches[0]
    invoice = service.sales_commit(pharmacist, [{"drug_id": drug, "quantity": 3}])
    assert invoice["lines"][0]["receipt_id"] == first["receipt_id"]
    manual = next(batch for batch in batches if batch["physical_qty"] > 3)
    invoice = service.sales_commit(pharmacist, [{"drug_id": drug, "quantity": 1,
                                                "receipt_id": manual["receipt_id"]}])
    assert invoice["lines"][0]["selection_mode"] == "manual"
    assert invoice["lines"][0]["receipt_id"] == manual["receipt_id"]
    with service.db.read() as conn:
        event = conn.execute("SELECT description FROM audit_events WHERE operation_type='sale' "
                             "ORDER BY event_id DESC LIMIT 1").fetchone()
    assert "دستی" in event["description"]


def test_return_restock_and_waste(service, manager, pharmacist):
    drug = drug_id(service, manager, "DRG-001")
    invoice = service.sales_commit(pharmacist, [{"drug_id": drug, "quantity": 2}])
    detail = service.sales_detail(pharmacist, invoice["invoice_no"])
    line = detail["lines"][0]
    before = next(batch for batch in service.stock_batches(manager, drug)
                  if batch["receipt_id"] == line["receipt_id"])["physical_qty"]
    assert service.returns_create(pharmacist, line["line_id"], 1, "sound")["outcome"] == "restock"
    after = next(batch for batch in service.stock_batches(manager, drug)
                 if batch["receipt_id"] == line["receipt_id"])["physical_qty"]
    assert after == before + 1
    waste = service.returns_create(pharmacist, line["line_id"], 1, "damaged", "بستهٔ باز")
    assert waste["outcome"] == "waste"
    pending = [row for row in service.waste_list(manager) if row["status"] == "pending"]
    assert pending
    service.waste_finalize(manager, pending[-1]["waste_id"])
    with pytest.raises(QanunError):
        service.returns_create(pharmacist, line["line_id"], 1, "sound")


def test_waste_request_changes_stock_only_after_approval(service, manager, pharmacist):
    drug = drug_id(service, manager, "DRG-002")
    batch = service.stock_batches(pharmacist, drug)[0]
    before = batch["physical_qty"]
    service.waste_request(pharmacist, batch["receipt_id"], 2, "شکسته")
    pending = [row for row in service.waste_list(manager) if row["status"] == "pending"
               and row["quantity"] == 2]
    assert pending
    now = next(item for item in service.stock_batches(manager, drug)
               if item["receipt_id"] == batch["receipt_id"])["physical_qty"]
    assert now == before
    service.waste_finalize(manager, pending[0]["waste_id"])
    after = next(item for item in service.stock_batches(manager, drug)
                 if item["receipt_id"] == batch["receipt_id"])["physical_qty"]
    assert after == before - 2
    with pytest.raises(QanunError):
        service.waste_finalize(manager, pending[0]["waste_id"])


def test_direct_waste_is_manager_only(service, manager, pharmacist):
    drug = drug_id(service, manager, "DRG-002")
    batch = service.stock_batches(pharmacist, drug)[0]
    with pytest.raises(PermissionDenied):
        service.waste_create(pharmacist, batch["receipt_id"], 1, "دلیل")
    service.waste_create(manager, batch["receipt_id"], 1, "دلیل مدیریتی")


def test_patient_privacy(service, manager, pharmacist):
    patient = service.auth_patient("0012345678")
    invoices = service.sales_invoices(patient)
    assert len(invoices) == 1
    detail = service.sales_detail(patient, invoices[0]["invoice_no"])
    assert set(detail["lines"][0]) == {"brand_name", "quantity", "unit_sale_price"}
    assert set(detail["header"]) == {"invoice_no", "issued_at", "issuer", "patient_national_id"}
    other = service.auth_patient("0098765432")
    assert service.sales_invoices(other) == []
    with pytest.raises(PermissionDenied):
        service.sales_detail(other, invoices[0]["invoice_no"])


def test_substitutions_both_directions(service, manager, pharmacist):
    a = drug_id(service, manager, "DRG-001")
    b = drug_id(service, manager, "DRG-002")
    service.substitutions_set(pharmacist, a, b, "oneWay")
    assert [row["other_id"] for row in service.substitutions_list(manager, a)] == [b]
    assert service.substitutions_list(manager, b) == []
    service.substitutions_set(pharmacist, a, b, "twoWay")
    assert [row["other_id"] for row in service.substitutions_list(manager, b)] == [a]


def test_notice_reply_and_work_report(service, manager, pharmacist, warehouse):
    notice = service.notices_sent(manager)[0]["notice_id"]
    inbox = service.notices_inbox(pharmacist)
    assert inbox and inbox[0]["notice_id"] == notice
    service.notices_reply(pharmacist, notice, "انجام شد")
    service.work_reports_submit(pharmacist, notice, "شمارش کامل شد")
    detail = service.notices_detail(manager, notice)
    assert detail["replies"][0]["body"] == "انجام شد"
    assert detail["reports"][0]["body"] == "شمارش کامل شد"
    outsider = service.users_create(manager, "ph2", "pharma123", "داروساز دوم", "pharmacist")
    other = service.auth_login("ph2", "pharma123")
    with pytest.raises(PermissionDenied):
        service.notices_detail(other, notice)
    assert outsider


def test_backup_and_restore(service, manager, pharmacist):
    before = len(service.sales_invoices(manager))
    backup = service.backup_export(manager)
    drug = drug_id(service, manager, "DRG-001")
    service.sales_commit(pharmacist, [{"drug_id": drug, "quantity": 1}])
    assert len(service.sales_invoices(manager)) == before + 1
    service.backup_import(manager, backup["data"])
    assert len(service.sales_invoices(manager)) == before


def test_revision_advances_on_writes(service, manager):
    start = service.db.revision()
    service.drugs_set_price(manager, drug_id(service, manager, "DRG-001"), 50_000)
    assert service.db.revision() > start


def test_two_clients_cannot_sell_the_last_unit(server):
    first = Client(f"http://127.0.0.1:{server.port}")
    second = Client(f"http://127.0.0.1:{server.port}")
    first.login("pharmacist", "pharma123")
    second.login("pharmacist", "pharma123")
    drug = next(row["drug_id"] for row in first.call("drugs.list") if row["drug_code"] == "DRG-002")
    stock = first.call("stock.batches", drug_id=drug)[0]["physical_qty"]
    results = []
    barrier = threading.Barrier(2)

    def sell(client):
        barrier.wait()
        try:
            client.call("sales.commit", items=[{"drug_id": drug, "quantity": stock}])
            results.append("ok")
        except QanunError:
            results.append("rejected")

    threads = [threading.Thread(target=sell, args=(client,)) for client in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(results) == ["ok", "rejected"]
    assert first.call("stock.batches", drug_id=drug)[0]["physical_qty"] == 0


def test_dashboard_uses_sellable_stock_and_includes_expired(service, manager):
    drug = drug_id(service, manager, "DRG-002")
    expired_batch(service, manager, drug, 1, "LOT-OLD")
    with service.db.transaction() as conn:
        conn.execute("UPDATE drugs SET min_stock=10 WHERE drug_id=?", (drug,))
    dashboard = service.dashboard(manager)
    row = next(item for item in service.drugs_list(manager) if item["drug_id"] == drug)
    assert row["stock"] == 10
    assert row["sellable_stock"] == 9
    assert row["is_low_stock"]
    expired = next(item for item in dashboard["near"] if item["lot_number"] == "LOT-OLD")
    assert expired["days_left"] < 0
    assert any(item["brand_name"] == "ایبوپروفن ۴۰۰" and item["min_stock"] == 10
               for item in dashboard["low"])


def test_sale_cannot_use_same_batch_twice(service, pharmacist):
    drug = drug_id(service, pharmacist, "DRG-002")
    batch = service.stock_batches(pharmacist, drug)[0]
    quantity = batch["physical_qty"]
    with pytest.raises(QanunError):
        service.sales_commit(pharmacist, [
            {"drug_id": drug, "quantity": quantity, "receipt_id": batch["receipt_id"]},
            {"drug_id": drug, "quantity": 1, "receipt_id": batch["receipt_id"]}])
    assert service.stock_batches(pharmacist, drug)[0]["physical_qty"] == quantity


def test_pending_waste_cannot_make_stock_negative(service, manager, pharmacist):
    drug = drug_id(service, pharmacist, "DRG-002")
    batch = service.stock_batches(pharmacist, drug)[0]
    quantity = batch["physical_qty"]
    service.waste_request(pharmacist, batch["receipt_id"], quantity, "درخواست هم‌زمان")
    service.sales_commit(pharmacist, [{"drug_id": drug, "quantity": quantity}])
    pending = next(item for item in service.waste_list(manager)
                   if item["receipt_id"] == batch["receipt_id"] and item["quantity"] == quantity)
    with pytest.raises(QanunError):
        service.waste_finalize(manager, pending["waste_id"])
    assert service.stock_batches(pharmacist, drug)[0]["physical_qty"] == 0


def test_non_sale_exit_uses_fefo_and_blocks_expired(service, manager, warehouse):
    drug = drug_id(service, manager, "DRG-001")
    batches = [item for item in service.stock_batches(warehouse, drug) if item["sellable"]]
    first, second = batches[0], batches[1]
    with pytest.raises(QanunError):
        service.stock_exit(warehouse, receipt_id=first["receipt_id"], quantity=1,
                           reason="تلاش برای دور زدن مسیر ضایعات", exit_type="ضایعات")
    service.stock_exit(warehouse, quantity=1, reason="مصرف داخلی", drug_id=drug)
    with service.db.read() as conn:
        event = conn.execute("SELECT receipt_id, selection_mode FROM non_sale_exits "
                             "ORDER BY exit_id DESC LIMIT 1").fetchone()
    assert event["receipt_id"] == first["receipt_id"]
    assert event["selection_mode"] == "FEFO"
    service.stock_exit(warehouse, receipt_id=second["receipt_id"], quantity=1,
                       reason="خروج دستی")
    with service.db.read() as conn:
        event = conn.execute("SELECT selection_mode FROM non_sale_exits "
                             "ORDER BY exit_id DESC LIMIT 1").fetchone()
    assert event["selection_mode"] == "manual"
    expired = expired_batch(service, manager, drug, 5, "LOT-OLD")
    with pytest.raises(QanunError):
        service.stock_exit(warehouse, receipt_id=expired, quantity=1, reason="سری منقضی")
    with pytest.raises(QanunError):
        service.stock_exit(warehouse, drug_id=drug, quantity=69, reason="بیش از موجودی")
    with service.db.read() as conn:
        balance = conn.execute("SELECT physical_qty FROM batch_balances WHERE receipt_id=?",
                               (expired,)).fetchone()
    assert balance["physical_qty"] == 5


def test_manager_can_define_location_kinds(service, manager):
    location = service.locations_create(manager, "انبار اصلی", "warehouse")
    rows = service.locations_list(manager)
    assert any(row["location_id"] == location and row["kind"] == "warehouse" for row in rows)
