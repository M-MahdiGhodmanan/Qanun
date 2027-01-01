"""FR-17 & FR-19: Drug location display and Patient Section tests (pytest).

Covers:
- FR-17: Exact storage location (`shelf_name` / `shelf_id`) exposed during
  drug search/detail (`drugs_detail`, `stock_batches`) AND during stock
  exit/sale (`sales_quote`, `sales_commit`, `sales_detail`, `stock_exit`).
- FR-19: Patient login (`auth_patient` and HTTP `Client.patient_login` via
  `national_id`) grants read-only access to ONLY their own invoices (items and
  selling prices), while blocking inventory, purchase costs, other patients'
  invoices, and any write/edit/delete operations.
"""

from datetime import date, timedelta

import pytest

from client import Client
from service import PermissionDenied


def expiry(days):
    return (date.today() + timedelta(days=days)).isoformat()


def test_exact_storage_location_displayed_in_search_detail_and_sales_exit(
    service, manager, pharmacist, warehouse
):
    drug_id = service.drugs_create(
        manager,
        {
            "drug_code": "FR17-LOC",
            "barcode": "626FR17LOC",
            "brand_name": "داروی موقعیت",
            "generic_name": "LocDrug",
            "manufacturer": "سازنده",
            "dose": "50mg",
            "form": "قرص",
            "category": "OTC",
            "storage_profile_id": 1,
            "official_price": 30_000,
            "min_stock": 2,
        },
    )
    shelf_1 = service.locations_create(warehouse, "راهرو الف - قفسه ۳", kind="shelf", profile_ids=[1])
    shelf_2 = service.locations_create(warehouse, "راهرو ب - قفسه ۷", kind="shelf", profile_ids=[1])

    r1 = service.stock_receive(warehouse, drug_id, "LOC-EARLY", expiry(30), 4, 15_000, "تأمین", shelf_1)
    service.stock_receive(warehouse, drug_id, "LOC-LATE", expiry(120), 6, 16_000, "تأمین", shelf_2)

    # Search detail & batch breakdown expose exact shelf_id and shelf_name
    detail = service.drugs_detail(pharmacist, drug_id)
    assert [(b["lot_number"], b["shelf_name"]) for b in detail["batches"]] == [
        ("LOC-EARLY", "راهرو الف - قفسه ۳"),
        ("LOC-LATE", "راهرو ب - قفسه ۷"),
    ]
    batches = service.stock_batches(warehouse, drug_id)
    assert [(b["shelf_id"], b["shelf_name"]) for b in batches] == [
        (shelf_1, "راهرو الف - قفسه ۳"),
        (shelf_2, "راهرو ب - قفسه ۷"),
    ]

    # Stock exit deducts from the exact shelf shown in stock_batches
    service.stock_exit(
        warehouse, receipt_id=r1["receipt_id"], quantity=1, reason="نمونه آزمایشگاهی"
    )
    after_exit = {b["lot_number"]: (b["physical_qty"], b["shelf_name"]) for b in service.stock_batches(warehouse, drug_id)}
    assert after_exit["LOC-EARLY"] == (3, "راهرو الف - قفسه ۳")

    # Sale quote, commit, and invoice detail expose exact shelf_name per line
    quote = service.sales_quote(pharmacist, [{"drug_id": drug_id, "quantity": 5}])
    assert quote["ok"] is True
    assert [(l["shelf_id"], l["shelf_name"]) for l in quote["lines"]] == [
        (shelf_1, "راهرو الف - قفسه ۳"),
        (shelf_2, "راهرو ب - قفسه ۷"),
    ]

    sale = service.sales_commit(pharmacist, [{"drug_id": drug_id, "quantity": 5}])
    assert [(l["shelf_id"], l["shelf_name"]) for l in sale["lines"]] == [
        (shelf_1, "راهرو الف - قفسه ۳"),
        (shelf_2, "راهرو ب - قفسه ۷"),
    ]

    invoice = service.sales_detail(pharmacist, sale["invoice_no"])
    assert [(l["lot_number"], l["shelf_name"]) for l in invoice["lines"]] == [
        ("LOC-EARLY", "راهرو الف - قفسه ۳"),
        ("LOC-LATE", "راهرو ب - قفسه ۷"),
    ]


def test_patient_mode_readonly_own_invoices_and_blocks_other_data(
    service, manager, pharmacist, warehouse
):
    drug_id = service.drugs_list(pharmacist)[0]["drug_id"]
    inv_p1 = service.sales_commit(
        pharmacist,
        [{"drug_id": drug_id, "quantity": 2, "prescription_no": "RX-101"}],
        national_id="1122334455",
    )
    inv_p2 = service.sales_commit(
        pharmacist,
        [{"drug_id": drug_id, "quantity": 1, "prescription_no": "RX-102"}],
        national_id="5544332211",
    )

    patient = service.auth_patient("1122334455")
    assert patient["role"] == "patient"

    own_list = service.sales_invoices(patient)
    assert [row["invoice_no"] for row in own_list] == [inv_p1["invoice_no"]]

    own_detail = service.sales_detail(patient, inv_p1["invoice_no"])
    assert own_detail["lines"]
    for line in own_detail["lines"]:
        assert set(line.keys()) == {"brand_name", "quantity", "unit_sale_price"}
        assert "purchase_price" not in line

    # Blocked from other patient's invoice, inventory, reports, and all mutations
    for forbidden in [
        lambda: service.sales_detail(patient, inv_p2["invoice_no"]),
        lambda: service.drugs_list(patient),
        lambda: service.drugs_detail(patient, drug_id),
        lambda: service.stock_batches(patient, drug_id),
        lambda: service.dashboard(patient),
        lambda: service.reports_stock(patient),
        lambda: service.reports_sales(patient),
        lambda: service.audit_list(patient),
        lambda: service.drugs_update(patient, drug_id, {"brand_name": "تغییر"}),
        lambda: service.drugs_deactivate(patient, drug_id),
        lambda: service.locations_create(patient, "قفسه بیمار", kind="shelf"),
        lambda: service.sales_commit(patient, [{"drug_id": drug_id, "quantity": 1}]),
    ]:
        with pytest.raises(PermissionDenied):
            forbidden()


def test_http_client_patient_login_isolates_invoices(server):
    pharma_client = Client(f"http://127.0.0.1:{server.port}")
    pharma_client.login("pharmacist", "pharma123")
    drug_id = pharma_client.call("drugs.list")[0]["drug_id"]
    inv = pharma_client.call(
        "sales.commit",
        items=[{"drug_id": drug_id, "quantity": 1, "prescription_no": "RX-201"}],
        national_id="1234509876",
    )

    patient_client = Client(f"http://127.0.0.1:{server.port}")
    user = patient_client.patient_login("1234509876")
    assert user["role"] == "patient"

    invoices = patient_client.call("sales.invoices")
    assert [row["invoice_no"] for row in invoices] == [inv["invoice_no"]]
    detail = patient_client.call("sales.detail", invoice_no=inv["invoice_no"])
    assert detail["lines"][0]["quantity"] == 1
