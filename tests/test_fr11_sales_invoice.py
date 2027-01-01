"""FR-11 tests (pytest): Sales, prescription rules, invoice totals, and limits.

Tests both ``Service`` and HTTP ``Client(f"http://127.0.0.1:{server.port}")`` for:
- Selling via barcode scan or manual search + quantity with immediate stock deduction.
- Prescription validation: optional for ``OTC``, mandatory for ``prescription`` and ``controlled``.
- Optional ``national_id`` linking the invoice to the patient section (FR-19).
- Invoice structure: line items, quantities, selling prices, and total without tax.
- Blocking expired batches, quantities exceeding sellable stock, and quantities
  exceeding per-drug ``max_purchase_qty`` (FR-24).
"""

import pytest

from client import Client
from service import QanunError, StockShortage


def _drug(service, actor, query):
    return next(row for row in service.drugs_list(actor, query))


def test_sell_via_barcode_and_search_deducts_stock_immediately(service, pharmacist):
    otc = _drug(service, pharmacist, "DRG-001")
    rx = _drug(service, pharmacist, "DRG-003")

    # Search by barcode (scanner input) and by brand/code.
    otc_by_barcode = _drug(service, pharmacist, otc["barcode"])
    rx_by_code = _drug(service, pharmacist, "DRG-003")

    otc_before = otc_by_barcode["sellable_stock"]
    rx_before = rx_by_code["sellable_stock"]

    result = service.sales_commit(
        pharmacist,
        [
            {"drug_id": otc_by_barcode["drug_id"], "quantity": 2},
            {"drug_id": rx_by_code["drug_id"], "quantity": 1, "prescription_no": "RX-700"},
        ],
    )
    assert result["invoice_no"].startswith("INV-")
    assert _drug(service, pharmacist, otc["barcode"])["sellable_stock"] == otc_before - 2
    assert _drug(service, pharmacist, "DRG-003")["sellable_stock"] == rx_before - 1


def test_otc_prescription_optional_while_prescription_and_controlled_mandatory(service, manager, warehouse, pharmacist):
    otc = _drug(service, pharmacist, "DRG-001")
    rx = _drug(service, pharmacist, "DRG-003")

    # Create a controlled drug with stock so we test all 3 categories.
    profile_id = service.drugs_detail(manager, rx["drug_id"])["drug"]["storage_profile_id"]
    shelf_id = next(l["location_id"] for l in service.locations_list(manager) if l["kind"] == "shelf")
    ctrl_id = service.drugs_create(
        manager,
        {
            "drug_code": "CTRL-99",
            "barcode": "626999999999",
            "brand_name": "دیازپام ۱۰",
            "generic_name": "Diazepam",
            "manufacturer": "نمونه",
            "dose": "10mg",
            "form": "قرص",
            "category": "controlled",
            "storage_profile_id": profile_id,
            "official_price": 80_000,
            "min_stock": 2,
        },
    )
    service.stock_receive(warehouse, ctrl_id, "LOT-CTRL", "2028-05-01", 10, 40_000, "پخش", shelf_id)

    # OTC succeeds without prescription_no.
    otc_sale = service.sales_commit(pharmacist, [{"drug_id": otc["drug_id"], "quantity": 1}])
    assert otc_sale["lines"][0]["prescription_no"] is None

    # prescription and controlled reject missing/blank prescription_no.
    for drug_id in (rx["drug_id"], ctrl_id):
        for bad_rx in (None, "", "   "):
            with pytest.raises(QanunError):
                service.sales_commit(
                    pharmacist,
                    [{"drug_id": drug_id, "quantity": 1, "prescription_no": bad_rx}],
                )

    # Both succeed when prescription_no is provided.
    combined = service.sales_commit(
        pharmacist,
        [
            {"drug_id": rx["drug_id"], "quantity": 1, "prescription_no": "RX-11"},
            {"drug_id": ctrl_id, "quantity": 1, "prescription_no": "CTRL-22"},
        ],
    )
    assert [l["prescription_no"] for l in combined["lines"]] == ["RX-11", "CTRL-22"]


def test_invoice_lines_quantities_selling_price_total_without_tax_and_patient_link(service, pharmacist):
    otc = _drug(service, pharmacist, "DRG-001")
    rx = _drug(service, pharmacist, "DRG-003")

    sale = service.sales_commit(
        pharmacist,
        [
            {"drug_id": otc["drug_id"], "quantity": 3},
            {"drug_id": rx["drug_id"], "quantity": 2, "prescription_no": "RX-555"},
        ],
        national_id="5555555555",
    )

    expected_total = 3 * otc["official_price"] + 2 * rx["official_price"]
    assert sale["total"] == expected_total
    assert sum(l["quantity"] * l["unit_sale_price"] for l in sale["lines"]) == sale["total"]

    detail = service.sales_detail(pharmacist, sale["invoice_no"])
    assert detail["header"]["patient_national_id"] == "5555555555"
    assert detail["total"] == expected_total
    assert len(detail["lines"]) == 2

    # Linked patient can see the invoice in Patient mode.
    patient = service.auth_patient("5555555555")
    assert [h["invoice_no"] for h in service.sales_invoices(patient)] == [sale["invoice_no"]]


def test_blocks_expired_batch_and_over_stock_and_max_purchase_qty(service, manager, warehouse, pharmacist, database):
    otc = _drug(service, pharmacist, "DRG-001")
    drug_id = otc["drug_id"]
    shelf_id = next(l["location_id"] for l in service.locations_list(manager) if l["kind"] == "shelf")

    # Insert an expired batch and verify it cannot be sold manually.
    with database.transaction() as conn:
        exp_receipt_id = conn.execute(
            """INSERT INTO batches(drug_id, shelf_id, received_by, lot_number, received_at,
               expiry_date, received_qty, purchase_price, supplier_name)
               VALUES (?, ?, ?, 'LOT-OLD', '2019-01-01 09:00:00', '2020-01-01', 5, 1000, 'پخش')""",
            (drug_id, shelf_id, warehouse["user_id"]),
        ).lastrowid

    with pytest.raises(StockShortage):
        service.sales_commit(
            pharmacist,
            [{"drug_id": drug_id, "quantity": 1, "receipt_id": exp_receipt_id}],
        )

    # Quantity exceeding sellable stock is blocked.
    sellable = _drug(service, pharmacist, "DRG-001")["sellable_stock"]
    with pytest.raises(StockShortage):
        service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": sellable + 1}])

    # FR-24: per-drug max_purchase_qty enforcement (including split cart lines).
    service.drugs_update(manager, drug_id, {"max_purchase_qty": 2})
    with pytest.raises(QanunError):
        service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 3}])
    with pytest.raises(QanunError):
        service.sales_commit(
            pharmacist,
            [{"drug_id": drug_id, "quantity": 1}, {"drug_id": drug_id, "quantity": 2}],
        )
    # Within limit succeeds.
    ok_sale = service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 2}])
    assert ok_sale["total"] == 2 * otc["official_price"]


def test_http_client_sales_commit_and_invoice_retrieval(server):
    pharm = Client(f"http://127.0.0.1:{server.port}")
    pharm.login("pharmacist", "pharma123")

    rx = next(r for r in pharm.call("drugs.list", query="DRG-003"))
    before = rx["sellable_stock"]

    sale = pharm.call(
        "sales.commit",
        items=[{"drug_id": rx["drug_id"], "quantity": 2, "prescription_no": "RX-HTTP"}],
        national_id="6666666666",
    )
    assert sale["total"] == 2 * rx["official_price"]
    after = next(r for r in pharm.call("drugs.list", query="DRG-003"))["sellable_stock"]
    assert after == before - 2

    detail = pharm.call("sales.detail", invoice_no=sale["invoice_no"])
    assert detail["header"]["patient_national_id"] == "6666666666"
    assert detail["total"] == sale["total"]
