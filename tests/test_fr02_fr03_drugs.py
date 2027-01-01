"""Strict TDD pytest suite for FR-02 (Drug Management) and FR-03 (Drug Info & Barcode)."""

import sqlite3
from datetime import date, timedelta

import pytest

from service import CATEGORIES, PermissionDenied, QanunError


def future_date(days=90):
    return (date.today() + timedelta(days=days)).isoformat()


def base_drug_payload(service, actor, **overrides):
    profile_id = service.profiles_list(actor)[0]["profile_id"]
    payload = {
        "drug_code": "TST-001",
        "barcode": "6260123456001",
        "brand_name": "آموکسی‌سیلین تست",
        "generic_name": "Amoxicillin",
        "manufacturer": "داروسازی فارابی",
        "dose": "500 mg",
        "form": "کپسول",
        "category": "prescription",
        "storage_profile_id": profile_id,
        "official_price": 45_000,
        "min_stock": 10,
        "max_purchase_qty": 5,
    }
    payload.update(overrides)
    return payload


def test_only_manager_can_create_update_and_deactivate_drugs(service, manager, pharmacist, warehouse):
    """FR-02: ONLY Manager can register, edit, and deactivate drugs; Pharmacist & Storekeeper must be blocked.

    Red-phase TDD note:
    - `service.py` currently uses `_require(actor, "pharmacist")` on `drugs_create`, `drugs_update`,
      and `drugs_deactivate`, which allows `pharmacist` to mutate the drug catalog.
    - Per FR-02, `pharmacist` (as well as `warehouseKeeper`) MUST raise `PermissionDenied`.
    """
    drug_id = service.drugs_create(manager, base_drug_payload(service, manager))
    assert service.drugs_detail(manager, drug_id)["drug"]["brand_name"] == "آموکسی‌سیلین تست"

    for unauthorized in (warehouse, pharmacist):
        with pytest.raises(PermissionDenied):
            service.drugs_create(
                unauthorized,
                base_drug_payload(service, manager, drug_code="TST-UNAUTH", barcode="6260999999001"),
            )
        with pytest.raises(PermissionDenied):
            service.drugs_update(unauthorized, drug_id, {"brand_name": "ویرایش غیرمجاز"})
        with pytest.raises(PermissionDenied):
            service.drugs_deactivate(unauthorized, drug_id)

    detail = service.drugs_detail(manager, drug_id)["drug"]
    assert detail["brand_name"] == "آموکسی‌سیلین تست"
    assert detail["is_active"] == 1


def test_deactivation_is_soft_delete_and_preserves_history(service, manager, pharmacist, warehouse):
    """FR-02: Deactivation sets is_active=0, blocks new stock/sales, and preserves prior sales, receipts, and audit."""
    drug_id = service.drugs_create(manager, base_drug_payload(service, manager, category="OTC"))
    shelf_id = service.locations_suggest(warehouse, drug_id)[0]["location_id"]

    receipt = service.stock_receive(
        warehouse, drug_id, "LOT-SOFT-1", future_date(90), 10, 20_000, "تأمین‌کننده نمونه", shelf_id
    )
    invoice = service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 3}])

    service.drugs_deactivate(manager, drug_id)

    # Soft-deleted: row exists with is_active=0 and is excluded from active drugs
    detail = service.drugs_detail(manager, drug_id)["drug"]
    assert detail["is_active"] == 0
    assert not any(row["drug_id"] == drug_id and row["active"] for row in service.drugs_list(manager))

    # Deactivated drug cannot be received or sold
    with pytest.raises(QanunError):
        service.stock_receive(
            warehouse, drug_id, "LOT-SOFT-2", future_date(90), 5, 20_000, "تأمین‌کننده نمونه", shelf_id
        )
    with pytest.raises(QanunError):
        service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 1}])

    # Prior sales, receipts, and audit history are preserved
    inv_detail = service.sales_detail(pharmacist, invoice["invoice_no"])
    assert inv_detail["lines"][0]["quantity"] == 3
    assert inv_detail["lines"][0]["unit_sale_price"] == 45_000

    batches = service.stock_batches(warehouse, drug_id)
    assert len(batches) == 1
    assert batches[0]["receipt_id"] == receipt["receipt_id"]
    assert batches[0]["physical_qty"] == 7

    audit_ops = [
        e["operation_type"] for e in service.audit_list(manager)
        if e["brand_name"] == "آموکسی‌سیلین تست"
    ]
    assert {"drug_create", "receipt", "drug_archive"}.issubset(set(audit_ops))


def test_valid_and_invalid_categories(service, manager):
    """FR-02: Each drug must belong to OTC, prescription, or controlled; invalid categories are rejected."""
    assert CATEGORIES == ("OTC", "prescription", "controlled")

    created_ids = []
    for idx, cat in enumerate(CATEGORIES):
        did = service.drugs_create(
            manager,
            base_drug_payload(
                service,
                manager,
                drug_code=f"CAT-{idx}",
                barcode=f"626012345610{idx}",
                category=cat,
            ),
        )
        created_ids.append(did)
        assert service.drugs_detail(manager, did)["drug"]["category"] == cat

    for bad_cat in ("", "otc", "RX", "CONTROLLED", "invalid", None, 123):
        with pytest.raises(QanunError):
            service.drugs_create(
                manager,
                base_drug_payload(
                    service,
                    manager,
                    drug_code="CAT-BAD",
                    barcode="6260123456999",
                    category=bad_cat,
                ),
            )
        with pytest.raises(QanunError):
            service.drugs_update(manager, created_ids[0], {"category": bad_cat})


def test_all_drug_details_stored_and_editable(service, manager):
    """FR-03: All 10 required drug detail fields are stored, trimmed, and editable."""
    payload = base_drug_payload(
        service,
        manager,
        drug_code="  DTL-100 ",
        barcode=" 6260555444333 ",
        brand_name="  استامینوفن  ",
        generic_name=" Acetaminophen ",
        manufacturer=" عبیدی ",
        dose=" 325 mg ",
        form=" قرص ",
        category="OTC",
        official_price=15_000,
    )
    drug_id = service.drugs_create(manager, payload)
    stored = service.drugs_detail(manager, drug_id)["drug"]

    for field in (
        "drug_code", "barcode", "brand_name", "generic_name",
        "manufacturer", "dose", "form", "category",
    ):
        assert stored[field] == payload[field].strip()
    assert stored["storage_profile_id"] == payload["storage_profile_id"]
    assert stored["official_price"] == 15_000

    service.drugs_update(manager, drug_id, {"brand_name": "استامینوفن ۵۰۰", "dose": "500 mg"})
    updated = service.drugs_detail(manager, drug_id)["drug"]
    assert updated["brand_name"] == "استامینوفن ۵۰۰"
    assert updated["dose"] == "500 mg"
    assert updated["drug_code"] == "DTL-100"


def test_selling_price_manager_only_and_purchase_price_per_receipt(service, manager, pharmacist, warehouse):
    """FR-03: Selling price is set/edited ONLY by Manager; purchase_price is recorded per stock receipt."""
    drug_id = service.drugs_create(manager, base_drug_payload(service, manager, official_price=50_000))
    shelf_id = service.locations_suggest(warehouse, drug_id)[0]["location_id"]

    # Non-managers cannot set or change selling price
    for unauthorized in (pharmacist, warehouse):
        with pytest.raises(PermissionDenied):
            service.drugs_set_price(unauthorized, drug_id, 99_000)
        with pytest.raises(PermissionDenied):
            service.drugs_update(unauthorized, drug_id, {"official_price": 99_000})
    assert service.drugs_detail(manager, drug_id)["drug"]["official_price"] == 50_000

    # Storekeeper receives two batches with different purchase_price values
    r1 = service.stock_receive(warehouse, drug_id, "L-1", future_date(60), 5, 28_000, "پخش الف", shelf_id)
    r2 = service.stock_receive(warehouse, drug_id, "L-2", future_date(120), 8, 33_000, "پخش ب", shelf_id)

    batches = {b["receipt_id"]: b for b in service.stock_batches(warehouse, drug_id)}
    assert batches[r1["receipt_id"]]["purchase_price"] == 28_000
    assert batches[r2["receipt_id"]]["purchase_price"] == 33_000
    assert service.drugs_detail(manager, drug_id)["drug"]["official_price"] == 50_000

    # Manager updates selling price; receipt purchase prices remain unchanged
    service.drugs_set_price(manager, drug_id, 58_000)
    assert service.drugs_detail(manager, drug_id)["drug"]["official_price"] == 58_000
    batches_after = {b["receipt_id"]: b for b in service.stock_batches(warehouse, drug_id)}
    assert batches_after[r1["receipt_id"]]["purchase_price"] == 28_000
    assert batches_after[r2["receipt_id"]]["purchase_price"] == 33_000

    price_events = [
        e for e in service.audit_list(manager)
        if e["brand_name"] == "آموکسی‌سیلین تست" and e["operation_type"] == "price_change"
    ]
    assert len(price_events) == 1
    assert "50000" in price_events[0]["description"]
    assert "58000" in price_events[0]["description"]


def test_barcode_scanner_and_manual_entry_and_duplicate_rejection(service, manager):
    """FR-03: Barcode accepts scanner/manual input during create/edit and rejects duplicate/empty barcodes."""
    # USB keyboard-emulating scanner input with trailing CR/LF
    id1 = service.drugs_create(
        manager,
        base_drug_payload(service, manager, drug_code="BC-1", barcode="6260888777666\r\n"),
    )
    assert service.drugs_detail(manager, id1)["drug"]["barcode"] == "6260888777666"
    found = service.drugs_list(manager, "6260888777666")
    assert len(found) == 1 and found[0]["drug_id"] == id1

    # Duplicate barcode rejected on create
    with pytest.raises((QanunError, sqlite3.IntegrityError)):
        service.drugs_create(
            manager,
            base_drug_payload(service, manager, drug_code="BC-2", barcode="6260888777666"),
        )

    # Empty/whitespace barcode rejected
    with pytest.raises(QanunError):
        service.drugs_create(
            manager,
            base_drug_payload(service, manager, drug_code="BC-EMPTY", barcode="   "),
        )

    # Create second drug with unique barcode, then attempt duplicate barcode on edit
    id2 = service.drugs_create(
        manager,
        base_drug_payload(service, manager, drug_code="BC-3", barcode="6260888777000"),
    )
    with pytest.raises((QanunError, sqlite3.IntegrityError)):
        service.drugs_update(manager, id2, {"barcode": "6260888777666"})

    # Manual barcode update to a new unique barcode succeeds
    service.drugs_update(manager, id2, {"barcode": "6260888777111"})
    assert service.drugs_detail(manager, id2)["drug"]["barcode"] == "6260888777111"
