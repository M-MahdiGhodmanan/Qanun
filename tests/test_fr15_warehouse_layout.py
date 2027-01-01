"""FR-15: Warehouse layout definition tests (pytest, strict TDD).

Covers:
- Storekeeper (`warehouseKeeper`) and Manager (`manager`) defining, specifying,
  and naming storage locations (`warehouse`, `section`, `shelf`) via
  `locations_create` and listing them via `locations_list`.
- Restricting location creation to authorized roles (`warehouseKeeper` /
  `manager`), blocking `pharmacist` and `patient` with `PermissionDenied`.
- Rejecting empty/whitespace names and invalid location kinds (`QanunError`).
- Rejecting duplicate location names (Red-phase TDD if `storage_locations.name`
  allows duplicates).
"""

import pytest

from service import PermissionDenied, QanunError


def test_storekeeper_defines_warehouse_section_and_shelf_locations(service, warehouse):
    wh_id = service.locations_create(
        warehouse, "انبار تست ۱۵", kind="warehouse", description="انبار اصلی"
    )
    sec_id = service.locations_create(
        warehouse, "بخش تست ۱۵", kind="section", description="بخش دارویی"
    )
    shelf_id = service.locations_create(
        warehouse, "قفسه تست ۱۵", kind="shelf", description="قفسه دمای اتاق", profile_ids=[1]
    )

    by_id = {loc["location_id"]: loc for loc in service.locations_list(warehouse)}
    assert by_id[wh_id]["name"] == "انبار تست ۱۵"
    assert by_id[wh_id]["kind"] == "warehouse"
    assert by_id[sec_id]["name"] == "بخش تست ۱۵"
    assert by_id[sec_id]["kind"] == "section"
    assert by_id[shelf_id]["name"] == "قفسه تست ۱۵"
    assert by_id[shelf_id]["kind"] == "shelf"


def test_restricts_location_creation_to_storekeeper_and_manager(
    service, warehouse, pharmacist
):
    patient = service.auth_patient("0012345678")

    with pytest.raises(PermissionDenied):
        service.locations_create(pharmacist, "قفسه داروساز", kind="shelf")

    with pytest.raises(PermissionDenied):
        service.locations_create(patient, "قفسه بیمار", kind="shelf")

    # Storekeeper is allowed
    loc_id = service.locations_create(warehouse, "قفسه مجاز انباردار", kind="shelf")
    assert loc_id > 0


def test_rejects_empty_names_and_invalid_kinds(service, warehouse):
    for bad_name in ["", "   ", "\t\n", None]:
        with pytest.raises(QanunError):
            service.locations_create(warehouse, bad_name, kind="shelf")

    with pytest.raises(QanunError):
        service.locations_create(warehouse, "محل نامعتبر", kind="freezer")


def test_rejects_duplicate_location_names(service, warehouse):
    """[Strict FR-15] Duplicate storage location names must be rejected."""
    service.locations_create(warehouse, "قفسه تکراری تست", kind="shelf", profile_ids=[1])

    with pytest.raises(QanunError):
        service.locations_create(warehouse, "قفسه تکراری تست", kind="shelf", profile_ids=[1])
