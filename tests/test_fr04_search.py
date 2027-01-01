from datetime import date, timedelta

from conftest import drug_id


def expiry(days):
    return (date.today() + timedelta(days=days)).isoformat()


def create_test_drug(service, actor, **overrides):
    profiles = service.profiles_list(actor)
    data = {
        "brand_name": "آزیترومایسین ۵۰۰",
        "drug_code": "AZI-500",
        "barcode": "6260007778881",
        "generic_name": "Azithromycin",
        "manufacturer": "داروسازی نمونه",
        "dose": "500mg",
        "form": "قرص",
        "category": "prescription",
        "storage_profile_id": profiles[0]["profile_id"],
        "min_stock": 5,
        "official_price": 85_000,
    }
    data.update(overrides)
    return service.drugs_create(actor, data)


def compatible_shelf_id(service, actor, drug_pk):
    detail = service.drugs_detail(actor, drug_pk)
    profile_id = detail["drug"]["storage_profile_id"]
    for loc in service.locations_list(actor):
        if loc["kind"] == "shelf" and str(profile_id) in (loc.get("profile_ids") or "").split(","):
            return loc["location_id"]
    shelves = [loc["location_id"] for loc in service.locations_list(actor) if loc["kind"] == "shelf"]
    return shelves[0]


def test_search_by_brand_generic_code_and_barcode_manual_and_scanner(service, manager, pharmacist):
    azi_id = create_test_drug(service, manager)
    cip_id = create_test_drug(
        service,
        manager,
        brand_name="سیپروفلوکساسین ۵۰۰",
        drug_code="CIP-500",
        barcode="6260007779997",
        generic_name="Ciprofloxacin",
        category="OTC",
    )

    for query, expected_id in [
        ("آزیترو", azi_id),
        ("Azithromycin", azi_id),
        ("ciprofloxacin", cip_id),
        ("AZI-500", azi_id),
        ("CIP-500", cip_id),
        ("6260007779997", cip_id),
        # USB keyboard-emulating barcode scanner input with trailing CR/LF
        ("6260007778881\n", azi_id),
        (" 6260007778881\r\n", azi_id),
    ]:
        results = service.drugs_list(pharmacist, query)
        assert [r["drug_id"] for r in results] == [expected_id]

    assert len(service.drugs_list(pharmacist, "")) >= 2
    assert service.drugs_list(pharmacist, "NO-SUCH-DRUG-999") == []


def test_search_and_detail_via_http_client(client):
    results = client.call("drugs.list", query="DRG-001")
    assert len(results) == 1
    first = results[0]
    assert first["drug_code"] == "DRG-001"
    assert "sellable_stock" in first

    detail = client.call("drugs.detail", drug_id=first["drug_id"])
    assert detail["drug"]["drug_id"] == first["drug_id"]
    assert isinstance(detail["batches"], list)
    assert isinstance(detail["alternatives"], list)


def insert_expired_batch(service, actor, drug_pk, shelf_id, lot_number, quantity, days=-2):
    with service.db.transaction() as conn:
        cursor = conn.execute(
            """INSERT INTO batches(drug_id,shelf_id,received_by,lot_number,received_at,expiry_date,
               received_qty,purchase_price,supplier_name) VALUES (?,?,?,?,?,?,?,?,?)""",
            (drug_pk, shelf_id, actor["user_id"], lot_number, "2020-01-01 00:00:00", expiry(days),
             quantity, 50_000, "پخش ج"),
        )
        return cursor.lastrowid


def test_search_total_sellable_stock_excludes_expired(service, manager, pharmacist, warehouse):
    test_id = create_test_drug(service, manager)
    shelf_id = compatible_shelf_id(service, pharmacist, test_id)

    service.stock_receive(warehouse, test_id, "LOT-OK-1", expiry(90), 10, 50_000, "پخش الف", shelf_id)
    service.stock_receive(warehouse, test_id, "LOT-NEAR", expiry(20), 5, 50_000, "پخش ب", shelf_id)
    insert_expired_batch(service, warehouse, test_id, shelf_id, "LOT-EXP", 7, days=-1)

    row, = service.drugs_list(pharmacist, "AZI-500")
    assert row["sellable_stock"] == 15
    assert row["stock"] == 22


def test_detail_and_batches_show_lot_location_and_expiry_days(service, manager, pharmacist, warehouse):
    test_id = create_test_drug(service, manager)
    shelf_id = compatible_shelf_id(service, pharmacist, test_id)

    service.stock_receive(warehouse, test_id, "LOT-NORM", expiry(90), 8, 50_000, "پخش الف", shelf_id)
    service.stock_receive(warehouse, test_id, "LOT-YEL", expiry(45), 6, 50_000, "پخش الف", shelf_id)
    service.stock_receive(warehouse, test_id, "LOT-RED", expiry(15), 4, 50_000, "پخش الف", shelf_id)
    insert_expired_batch(service, warehouse, test_id, shelf_id, "LOT-EXP", 3, days=-2)

    detail = service.drugs_detail(pharmacist, test_id)
    batches = service.stock_batches(pharmacist, test_id)
    assert [b["lot_number"] for b in detail["batches"]] == [b["lot_number"] for b in batches]
    assert [(b["lot_number"], b["physical_qty"], b["shelf_id"], bool(b["shelf_name"])) for b in batches] == [
        ("LOT-EXP", 3, shelf_id, True),
        ("LOT-RED", 4, shelf_id, True),
        ("LOT-YEL", 6, shelf_id, True),
        ("LOT-NORM", 8, shelf_id, True),
    ]
    sellable_map = {b["lot_number"]: b["sellable"] for b in batches}
    assert sellable_map == {
        "LOT-EXP": False,
        "LOT-RED": True,
        "LOT-YEL": True,
        "LOT-NORM": True,
    }


def test_batch_exposes_explicit_expiry_status_band(service, database, manager, pharmacist, warehouse):
    """FR-04: Each batch in search/detail must include an explicit expiry status band.

    Gap: `drugs_detail` and `stock_batches` currently expose `days_left` and boolean
    `sellable`, but do not include an explicit `expiry_status` classification
    (e.g. 'expired', 'red', 'yellow', 'normal').
    """
    test_id = create_test_drug(service, manager)
    shelf_id = compatible_shelf_id(service, pharmacist, test_id)
    service.stock_receive(warehouse, test_id, "LOT-RED", expiry(15), 4, 50_000, "پخش الف", shelf_id)
    batches = service.stock_batches(pharmacist, test_id)
    assert "expiry_status" in batches[0]


def test_search_and_detail_include_defined_substitutes(service, manager, pharmacist, warehouse):
    primary_id = create_test_drug(service, manager)
    sub_id = create_test_drug(
        service,
        manager,
        brand_name="آزیترومایسین ۵۰۰ جایگزین",
        drug_code="AZI-500-ALT",
        barcode="6260007778889",
    )
    shelf_id = compatible_shelf_id(service, pharmacist, sub_id)
    service.stock_receive(warehouse, sub_id, "ALT-1", expiry(120), 9, 45_000, "پخش ب", shelf_id)

    service.substitutions_set(pharmacist, primary_id, sub_id, "twoWay")

    subs = service.substitutions_list(pharmacist, primary_id)
    assert [s["other_id"] for s in subs] == [sub_id]

    detail = service.drugs_detail(pharmacist, primary_id)
    assert [a["other_id"] for a in detail["alternatives"]] == [sub_id]
    assert detail["alternatives"][0]["stock"] == 9
