"""FR-01 tests (pytest): Authentication, password hashing, and strict RBAC.

Tests both ``Service`` and HTTP ``Client(f"http://127.0.0.1:{server.port}")`` for:
- ``auth.login`` (username/password) with hashed passwords (never plaintext).
- ``auth.patient`` (10-digit ``national_id``) and ``auth.logout``.
- Strict 4-role RBAC:
  1. ``manager``: full access (users, drugs, pricing, reports, backup, audit, operations).
  2. ``pharmacist``: sales, invoices, prescriptions, drug search, stock/location view,
     sales reports, substitute drugs; blocked from manager/warehouse-only operations.
  3. ``warehouseKeeper``: non-sales stock entry/exit, warehouse layout, move batches,
     view stock & warehouse reports; blocked from sales, invoices, prices, and users.
  4. ``patient``: read-only access to ONLY their own invoices; blocked from inventory,
     purchase cost, other patients' invoices, and any write operations.
"""

import pytest

from client import Client
from service import PermissionDenied, QanunError


def _drug_id(service, actor, code="DRG-003"):
    return next(row["drug_id"] for row in service.drugs_list(actor) if row["drug_code"] == code)


def _shelf_id(service, actor):
    return next(row["location_id"] for row in service.locations_list(actor) if row["kind"] == "shelf")


def _seed_sale_for_patient(service, pharmacist, national_id):
    drug = _drug_id(service, pharmacist)
    return service.sales_commit(
        pharmacist,
        [{"drug_id": drug, "quantity": 1, "prescription_no": "RX-100"}],
        national_id=national_id,
    )["invoice_no"]


# ---- 1. Authentication & Password Hashing (Service + HTTP Client) ----------


def test_passwords_are_hashed_never_plaintext_and_never_returned(service, database, manager):
    service.users_create(manager, "staff_a", "SameSecret!9", "کاربر الف", "pharmacist")
    service.users_create(manager, "staff_b", "SameSecret!9", "کاربر ب", "warehouseKeeper")

    with database.read() as conn:
        rows = conn.execute(
            "SELECT username, password_hash FROM users WHERE username IN ('staff_a', 'staff_b') ORDER BY username"
        ).fetchall()

    assert len(rows) == 2
    for row in rows:
        assert row["password_hash"]
        assert "SameSecret!9" not in row["password_hash"]
    assert rows[0]["password_hash"] != rows[1]["password_hash"]

    actor = service.auth_login("staff_a", "SameSecret!9")
    assert actor["role"] == "pharmacist"
    assert "password_hash" not in actor


def test_auth_login_and_patient_mode_reject_invalid_credentials(service):
    with pytest.raises(QanunError):
        service.auth_admin_login("admin", "wrong-password")
    with pytest.raises(QanunError):
        service.auth_login("nonexistent", "admin123")
    for bad_nid in ("", "123", "123456789a", "12345678901"):
        with pytest.raises(QanunError):
            service.auth_patient(bad_nid)

    patient = service.auth_patient("0011223344")
    assert patient["role"] == "patient"
    assert patient["national_id"] == "0011223344"
    assert patient["username"] is None


def test_unauthenticated_service_and_http_client_are_blocked(service, server):
    with pytest.raises(PermissionDenied):
        service.drugs_list(None)
    with pytest.raises(PermissionDenied):
        service.sales_invoices({})

    anon = Client(f"http://127.0.0.1:{server.port}")
    with pytest.raises(QanunError):
        anon.call("drugs.list")
    with pytest.raises(QanunError):
        anon.call("auth.me")


def test_http_client_login_logout_and_patient_auth(server):
    c = Client(f"http://127.0.0.1:{server.port}")
    user = c.admin_login("admin", "admin123")
    assert user["role"] == "manager"
    assert c.call("auth.me")["username"] == "admin"

    c.logout()
    assert c.token is None
    with pytest.raises(QanunError):
        c.call("auth.me")

    p = c.patient_login("0011223344")
    assert p["role"] == "patient"
    assert c.call("auth.me")["national_id"] == "0011223344"


# ---- 2. Manager Role (Full Access + Exclusive Pricing/Users/Audit) ---------


def test_manager_has_full_access_including_users_pricing_and_audit(service, manager):
    assert len(service.users_list(manager)) >= 2
    new_uid = service.users_create(manager, "new_ph", "Pass1234", "داروساز جدید", "pharmacist")
    service.users_update(manager, new_uid, "داروساز ویرایش‌شده", role="pharmacist")

    drug = _drug_id(service, manager)
    service.drugs_set_price(manager, drug, 55_000)
    assert service.drugs_detail(manager, drug)["drug"]["official_price"] == 55_000

    assert len(service.audit_list(manager)) >= 1
    assert "drugs" in service.dashboard(manager)
    assert isinstance(service.reports_stock(manager), list)
    assert isinstance(service.reports_sales(manager), list)
    backup = service.backup_export(manager)
    assert isinstance(backup, dict)


# ---- 3. Pharmacist Role (Sales, Search, Substitutes; Blocked from Admin/Warehouse) ----


def test_pharmacist_allowed_operations(service, pharmacist):
    drugs = service.drugs_list(pharmacist, "DRG-003")
    assert len(drugs) == 1
    drug = drugs[0]["drug_id"]
    alt = _drug_id(service, pharmacist, "DRG-001")

    assert len(service.stock_batches(pharmacist, drug)) >= 1
    assert len(service.locations_list(pharmacist)) >= 1

    service.substitutions_set(pharmacist, drug, alt, "oneWay")
    assert len(service.substitutions_list(pharmacist, drug)) == 1

    inv_no = service.sales_commit(
        pharmacist,
        [{"drug_id": drug, "quantity": 1, "prescription_no": "RX-501"}],
    )["invoice_no"]
    assert service.sales_detail(pharmacist, inv_no)["header"]["invoice_no"] == inv_no
    assert isinstance(service.reports_sales(pharmacist), list)


def test_pharmacist_blocked_from_pricing_users_audit_and_warehouse_ops(service, pharmacist):
    drug = _drug_id(service, pharmacist)
    shelf = _shelf_id(service, pharmacist)
    batch_id = service.stock_batches(pharmacist, drug)[0]["receipt_id"]

    blocked = [
        lambda: service.drugs_set_price(pharmacist, drug, 1_000),
        lambda: service.drugs_update(pharmacist, drug, {"official_price": 1_000}),
        lambda: service.users_list(pharmacist),
        lambda: service.users_create(pharmacist, "x", "Pass1234", "نام", "pharmacist"),
        lambda: service.audit_list(pharmacist),
        lambda: service.backup_export(pharmacist),
        lambda: service.locations_create(pharmacist, "قفسه جدید", "shelf"),
        lambda: service.locations_move_batch(pharmacist, batch_id, shelf),
        lambda: service.stock_receive(
            pharmacist, drug, "LOT-X", "2028-01-01", 5, 10_000, "تأمین", shelf
        ),
        lambda: service.stock_exit(pharmacist, receipt_id=batch_id, quantity=1, reason="مصرف"),
        lambda: service.reports_stock(pharmacist),
        lambda: service.reports_intake(pharmacist),
    ]
    for op in blocked:
        with pytest.raises(PermissionDenied):
            op()


# ---- 4. Storekeeper (`warehouseKeeper`) Role -------------------------------


def test_warehouse_keeper_allowed_operations(service, warehouse):
    drug = _drug_id(service, warehouse)
    profile_id = service.drugs_detail(warehouse, drug)["drug"]["storage_profile_id"]
    shelf = service.locations_create(warehouse, "قفسه انبار ۲", "shelf", profile_ids=[profile_id])
    receipt = service.stock_receive(
        warehouse, drug, "LOT-W1", "2028-06-01", 10, 20_000, "پخش رازی", shelf
    )
    receipt_id = receipt["receipt_id"]
    assert receipt_id > 0

    target_shelf = service.locations_suggest(warehouse, drug)[0]["location_id"]
    service.locations_move_batch(warehouse, receipt_id, target_shelf)
    service.stock_exit(
        warehouse, receipt_id=receipt_id, quantity=2, reason="مصرف داخلی", exit_type="internal"
    )

    assert len(service.stock_batches(warehouse, drug)) >= 1
    assert isinstance(service.reports_stock(warehouse), list)
    assert isinstance(service.reports_expiring(warehouse), list)
    assert isinstance(service.reports_intake(warehouse), list)


def test_warehouse_keeper_blocked_from_sales_invoices_prices_and_users(service, pharmacist, warehouse):
    """Strict FR-01 RBAC: Storekeeper must be blocked from sales, invoices, pricing, and users.

    Note (Red phase if failing): ``sales_invoices`` and ``sales_detail`` must NOT be
    accessible to ``warehouseKeeper``.
    """
    inv_no = _seed_sale_for_patient(service, pharmacist, "0011223344")
    drug = _drug_id(service, warehouse)

    blocked = [
        lambda: service.drugs_set_price(warehouse, drug, 1_000),
        lambda: service.users_list(warehouse),
        lambda: service.audit_list(warehouse),
        lambda: service.sales_quote(warehouse, [{"drug_id": drug, "quantity": 1}]),
        lambda: service.sales_commit(
            warehouse, [{"drug_id": drug, "quantity": 1, "prescription_no": "RX-9"}]
        ),
        lambda: service.sales_invoices(warehouse),
        lambda: service.sales_detail(warehouse, inv_no),
        lambda: service.reports_sales(warehouse),
    ]
    for op in blocked:
        with pytest.raises(PermissionDenied):
            op()


# ---- 5. Patient Role & Invoice Isolation (Service + HTTP Client) -----------


def test_patient_sees_only_own_invoices_and_no_cost_or_inventory(service, pharmacist):
    inv_own = _seed_sale_for_patient(service, pharmacist, "1111111111")
    inv_other = _seed_sale_for_patient(service, pharmacist, "2222222222")

    p1 = service.auth_patient("1111111111")
    headers = service.sales_invoices(p1)
    assert [row["invoice_no"] for row in headers] == [inv_own]

    detail = service.sales_detail(p1, inv_own)
    assert detail["header"]["invoice_no"] == inv_own
    for line in detail["lines"]:
        assert "purchase_price" not in line
        assert "receipt_id" not in line

    with pytest.raises(PermissionDenied):
        service.sales_detail(p1, inv_other)

    drug = _drug_id(service, pharmacist)
    for op in (
        lambda: service.drugs_list(p1),
        lambda: service.drugs_detail(p1, drug),
        lambda: service.stock_batches(p1, drug),
        lambda: service.locations_list(p1),
        lambda: service.dashboard(p1),
        lambda: service.reports_stock(p1),
        lambda: service.reports_sales(p1),
        lambda: service.audit_list(p1),
        lambda: service.sales_commit(p1, [{"drug_id": drug, "quantity": 1, "prescription_no": "RX"}]),
    ):
        with pytest.raises(PermissionDenied):
            op()


def test_http_client_enforces_rbac_across_roles(server):
    mgr = Client(f"http://127.0.0.1:{server.port}")
    mgr.admin_login("admin", "admin123")
    pharm = Client(f"http://127.0.0.1:{server.port}")
    pharm.login("pharmacist", "pharma123")
    keeper = Client(f"http://127.0.0.1:{server.port}")
    keeper.login("warehouse", "store123")

    drug = next(r["drug_id"] for r in pharm.call("drugs.list") if r["drug_code"] == "DRG-003")
    inv_own = pharm.call(
        "sales.commit",
        items=[{"drug_id": drug, "quantity": 1, "prescription_no": "RX-HTTP-1"}],
        national_id="3333333333",
    )["invoice_no"]
    inv_other = pharm.call(
        "sales.commit",
        items=[{"drug_id": drug, "quantity": 1, "prescription_no": "RX-HTTP-2"}],
        national_id="4444444444",
    )["invoice_no"]

    # Pharmacist cannot set drug price; Manager can.
    with pytest.raises(QanunError):
        pharm.call("drugs.set_price", drug_id=drug, price=99_000)
    mgr.call("drugs.set_price", drug_id=drug, price=52_000)

    # Storekeeper cannot commit a sale.
    with pytest.raises(QanunError):
        keeper.call("sales.commit", items=[{"drug_id": drug, "quantity": 1, "prescription_no": "RX"}])

    # Patient sees only own invoice over HTTP and cannot read inventory.
    pat = Client(f"http://127.0.0.1:{server.port}")
    pat.patient_login("3333333333")
    assert [r["invoice_no"] for r in pat.call("sales.invoices")] == [inv_own]
    with pytest.raises(QanunError):
        pat.call("sales.detail", invoice_no=inv_other)
    with pytest.raises(QanunError):
        pat.call("drugs.list")
