"""FR-14: System security, authentication, password hashing, RBAC, and audit tests (pytest).

Covers:
- Authentication (`auth_login`, `auth_patient`, `auth_logout`) and blocking
  unauthenticated (`actor=None`) requests with `PermissionDenied`.
- Salted/hashed passwords stored in `users` (never plaintext; distinct hashes
  for identical passwords).
- RBAC enforcement across all 4 roles (`manager`, `pharmacist`,
  `warehouseKeeper`, `patient`).
- `audit_events` (`audit_list`) recording sensitive operations (`stock_receive`,
  `stock_exit`, `drug_update`, `price_change`, `sale`, `login`, `logout`).
"""

from datetime import date, timedelta

import pytest

from service import PermissionDenied, QanunError


def expiry(days):
    return (date.today() + timedelta(days=days)).isoformat()


def test_passwords_are_salted_and_hashed_in_database(service, database, manager):
    service.users_create(manager, "staff_a", "SharedPass123", "کاربر الف", "pharmacist")
    service.users_create(manager, "staff_b", "SharedPass123", "کاربر ب", "warehouseKeeper")

    with database.read() as conn:
        rows = conn.execute(
            "SELECT username, password_hash FROM users WHERE username IN ('staff_a', 'staff_b')"
        ).fetchall()

    assert len(rows) == 2
    hashes = [row["password_hash"] for row in rows]
    assert hashes[0] != hashes[1]
    for h in hashes:
        assert h
        assert "SharedPass123" not in h


def test_authentication_and_unauthenticated_blocking(service, manager):
    with pytest.raises(PermissionDenied):
        service.drugs_list(None)
    with pytest.raises(PermissionDenied):
        service.dashboard(None)
    with pytest.raises(PermissionDenied):
        service.audit_list(None)

    with pytest.raises(QanunError):
        service.auth_admin_login("admin", "wrong-password")
    with pytest.raises(QanunError):
        service.auth_login("nonexistent", "admin123")
    with pytest.raises(QanunError):
        service.auth_patient("12345")

    patient = service.auth_patient("0012345678")
    assert patient["role"] == "patient"
    service.auth_logout(manager)


def test_rbac_enforcement_across_all_four_roles(
    service, manager, pharmacist, warehouse
):
    patient = service.auth_patient("0012345678")
    drug_id = service.drugs_list(manager)[0]["drug_id"]
    shelf_id = next(
        loc["location_id"] for loc in service.locations_list(warehouse) if loc["kind"] == "shelf"
    )

    # Pharmacist blocked from manager/warehouse-only ops
    for op in [
        lambda: service.users_list(pharmacist),
        lambda: service.drugs_set_price(pharmacist, drug_id, 99_000),
        lambda: service.locations_create(pharmacist, "قفسه غیرمجاز", kind="shelf"),
        lambda: service.stock_receive(pharmacist, drug_id, "L1", expiry(90), 5, 1000, "s", shelf_id),
        lambda: service.stock_exit(pharmacist, drug_id=drug_id, quantity=1, reason="تست"),
        lambda: service.audit_list(pharmacist),
    ]:
        with pytest.raises(PermissionDenied):
            op()

    # WarehouseKeeper blocked from manager/sales-only ops
    for op in [
        lambda: service.users_list(warehouse),
        lambda: service.drugs_set_price(warehouse, drug_id, 99_000),
        lambda: service.sales_quote(warehouse, [{"drug_id": drug_id, "quantity": 1}]),
        lambda: service.sales_commit(warehouse, [{"drug_id": drug_id, "quantity": 1}]),
        lambda: service.audit_list(warehouse),
    ]:
        with pytest.raises(PermissionDenied):
            op()

    # Patient blocked from inventory, reports, audit, and all mutations
    for op in [
        lambda: service.drugs_list(patient),
        lambda: service.stock_batches(patient, drug_id),
        lambda: service.dashboard(patient),
        lambda: service.reports_stock(patient),
        lambda: service.sales_quote(patient, [{"drug_id": drug_id, "quantity": 1}]),
        lambda: service.sales_commit(patient, [{"drug_id": drug_id, "quantity": 1}]),
        lambda: service.audit_list(patient),
    ]:
        with pytest.raises(PermissionDenied):
            op()


def test_audit_events_record_sensitive_operations(service, manager, pharmacist, warehouse):
    drug_id = service.drugs_create(
        manager,
        {
            "drug_code": "FR14-SEC",
            "barcode": "626FR14SEC",
            "brand_name": "داروی امنیتی",
            "generic_name": "SecDrug",
            "manufacturer": "سازنده",
            "dose": "10mg",
            "form": "قرص",
            "category": "OTC",
            "storage_profile_id": 1,
            "official_price": 20_000,
            "min_stock": 2,
        },
    )
    service.drugs_update(manager, drug_id, {"manufacturer": "سازنده جدید"})
    service.drugs_set_price(manager, drug_id, 25_000)
    shelf_id = service.locations_create(warehouse, "قفسه امنیت", kind="shelf", profile_ids=[1])

    rec = service.stock_receive(
        warehouse, drug_id, "SEC-LOT", expiry(90), 10, 12_000, "تأمین‌کننده", shelf_id
    )
    service.stock_exit(warehouse, receipt_id=rec["receipt_id"], quantity=2, reason="مصرف داخلی")
    service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 3}])
    service.auth_logout(pharmacist)

    events = service.audit_list(manager)
    op_types = {e["operation_type"] for e in events}
    for expected in [
        "login", "logout", "drug_create", "drug_update", "price_change",
        "location_create", "receipt", "non_sale_exit", "sale",
    ]:
        assert expected in op_types

    exit_event = next(e for e in events if e["operation_type"] == "non_sale_exit" and e["brand_name"] == "داروی امنیتی")
    assert exit_event["quantity_delta"] == -2
    assert exit_event["occurred_at"]
    assert exit_event["description"]
