"""FR-05: Stock receipt / entry tests (pytest, strict TDD).

Covers:
- Recording stock entry (`stock_receive`) by `warehouseKeeper` / `manager` with
  plain-text `supplier`, `drug_id`, `quantity` (>0), `purchase_price`,
  `lot_number`, and `expiry_date`.
- Rejecting expired batches, invalid inputs, inactive drugs, incompatible
  shelves, and unauthorized roles (`pharmacist`).
- Near-expiry warning/flagging (`days_left <= 60` warning on receipt;
  `<= 30` urgent / `<= 60` warning visibility in `dashboard` and
  `reports_expiring`).
- Deferred storage location assignment (UNIMPLEMENTED - Red phase):
  Per FR-05, storage location (`shelf_id`) assignment must be possible EITHER
  at receipt time OR later after receipt (`shelf_id=None` on `stock_receive`,
  then assigning a compatible shelf later via `locations_move_batch`).
"""

from datetime import date, timedelta

import pytest

from service import PermissionDenied, QanunError


def expiry(days):
    return (date.today() + timedelta(days=days)).isoformat()


def _create_drug_and_shelf(service, manager, warehouse, *, code="FR05-DRG", shelf_name="قفسه FR05"):
    drug_id = service.drugs_create(
        manager,
        {
            "drug_code": code,
            "barcode": f"626{code}",
            "brand_name": "داروی تست ورود",
            "generic_name": "TestGeneric",
            "manufacturer": "سازنده تست",
            "dose": "500mg",
            "form": "قرص",
            "category": "OTC",
            "storage_profile_id": 1,
            "official_price": 50_000,
            "min_stock": 5,
        },
    )
    shelf_id = service.locations_create(warehouse, shelf_name, kind="shelf", profile_ids=[1])
    return drug_id, shelf_id


def test_storekeeper_records_stock_entry_with_required_fields(service, manager, warehouse):
    drug_id, shelf_id = _create_drug_and_shelf(service, manager, warehouse)

    result = service.stock_receive(
        warehouse,
        drug_id=drug_id,
        lot_number="LOT-FR05-01",
        expiry_date=expiry(120),
        quantity=30,
        purchase_price=32_000,
        supplier="پخش دارویی رازی",
        shelf_id=shelf_id,
    )
    assert result["receipt_id"] > 0
    assert result["warning"] is None

    batches = service.stock_batches(warehouse, drug_id)
    assert len(batches) == 1
    batch = batches[0]
    assert batch["receipt_id"] == result["receipt_id"]
    assert batch["lot_number"] == "LOT-FR05-01"
    assert batch["expiry_date"] == expiry(120)
    assert batch["received_qty"] == 30
    assert batch["physical_qty"] == 30
    assert batch["purchase_price"] == 32_000
    assert batch["supplier_name"] == "پخش دارویی رازی"
    assert batch["shelf_id"] == shelf_id
    assert batch["shelf_name"] == "قفسه FR05"


def test_rejects_expired_batches_invalid_inputs_and_unauthorized_role(
    service, manager, warehouse, pharmacist
):
    drug_id, shelf_id = _create_drug_and_shelf(service, manager, warehouse, code="FR05-INV")
    incompatible_shelf = service.locations_create(
        warehouse, "قفسه یخچال تست", kind="shelf", profile_ids=[2]
    )

    valid = dict(
        drug_id=drug_id,
        lot_number="LOT-VALID",
        expiry_date=expiry(90),
        quantity=10,
        purchase_price=15_000,
        supplier="تأمین‌کننده نمونه",
        shelf_id=shelf_id,
    )

    for override in [
        {"expiry_date": expiry(-1)},
        {"expiry_date": expiry(-30)},
        {"expiry_date": "2025-02-29"},
        {"expiry_date": ""},
        {"quantity": 0},
        {"quantity": -5},
        {"purchase_price": -1},
        {"lot_number": "   "},
        {"supplier": ""},
        {"shelf_id": incompatible_shelf},
        {"drug_id": 999_999},
    ]:
        with pytest.raises(QanunError):
            service.stock_receive(warehouse, **{**valid, **override})

    with pytest.raises(PermissionDenied):
        service.stock_receive(pharmacist, **valid)

    assert service.stock_batches(warehouse, drug_id) == []


def test_near_expiry_warning_on_receipt_and_dashboard_flags(service, manager, warehouse):
    drug_id, shelf_id = _create_drug_and_shelf(service, manager, warehouse, code="FR05-EXP")

    urgent = service.stock_receive(
        warehouse, drug_id, "LOT-RED", expiry(20), 5, 10_000, "تأمین‌کننده", shelf_id
    )
    warning = service.stock_receive(
        warehouse, drug_id, "LOT-YEL", expiry(45), 7, 10_000, "تأمین‌کننده", shelf_id
    )
    normal = service.stock_receive(
        warehouse, drug_id, "LOT-OK", expiry(120), 9, 10_000, "تأمین‌کننده", shelf_id
    )

    assert urgent["warning"] is not None
    assert warning["warning"] is not None
    assert normal["warning"] is None

    near_lots = {row["lot_number"]: row["days_left"] for row in service.dashboard(warehouse)["near"]}
    assert near_lots["LOT-RED"] <= 30
    assert 30 < near_lots["LOT-YEL"] <= 60
    assert "LOT-OK" not in near_lots


def test_deferred_location_assignment_after_receipt(service, manager, warehouse):
    """[UNIMPLEMENTED] Allow shelf_id=None on stock_receive, then assign later.

    Expected FR-05 contract:
    - `stock_receive(..., shelf_id=None)` succeeds and records the batch
      without an assigned shelf (`shelf_id=None`).
    - `locations_move_batch(warehouse, receipt_id, shelf_id)` assigns the
      compatible storage shelf after receipt, and `stock_batches` reflects it.
    """
    drug_id, shelf_id = _create_drug_and_shelf(service, manager, warehouse, code="FR05-DEF")

    result = service.stock_receive(
        warehouse,
        drug_id=drug_id,
        lot_number="LOT-DEFER",
        expiry_date=expiry(100),
        quantity=12,
        purchase_price=20_000,
        supplier="پخش دارو",
        shelf_id=None,
    )
    batches = service.stock_batches(warehouse, drug_id)
    assert len(batches) == 1
    assert batches[0]["shelf_id"] is None

    service.locations_move_batch(warehouse, result["receipt_id"], shelf_id)
    updated = service.stock_batches(warehouse, drug_id)
    assert updated[0]["shelf_id"] == shelf_id
    assert updated[0]["shelf_name"] == "قفسه FR05"
