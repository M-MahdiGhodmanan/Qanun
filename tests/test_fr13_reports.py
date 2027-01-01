from datetime import date, timedelta

import pytest

from service import PermissionDenied


def test_dashboard_rbac_and_contents(service, manager, pharmacist, warehouse):
    patient = service.auth_patient("0012345678")

    for actor in (manager, pharmacist, warehouse):
        view = service.dashboard(actor)
        assert {"drugs", "units", "near", "low", "pending_waste"} <= set(view.keys())

    with pytest.raises(PermissionDenied):
        service.dashboard(patient)
    with pytest.raises(PermissionDenied):
        service.dashboard(None)


def test_warehouse_reports_rbac(service, manager, pharmacist, warehouse):
    patient = service.auth_patient("0012345678")

    for actor in (manager, warehouse):
        assert isinstance(service.reports_stock(actor), list)
        assert isinstance(service.reports_expiring(actor, 60), list)
        assert isinstance(service.reports_intake(actor), list)

    for forbidden in (pharmacist, patient):
        with pytest.raises(PermissionDenied):
            service.reports_stock(forbidden)
        with pytest.raises(PermissionDenied):
            service.reports_expiring(forbidden, 60)
        with pytest.raises(PermissionDenied):
            service.reports_intake(forbidden)


def test_pharmacy_reports_rbac(service, manager, pharmacist, warehouse):
    patient = service.auth_patient("0012345678")

    for actor in (manager, pharmacist):
        assert isinstance(service.reports_sales(actor), list)
        assert isinstance(service.reports_returns(actor), list)
        assert isinstance(service.reports_waste(actor), list)

    for forbidden in (warehouse, patient):
        with pytest.raises(PermissionDenied):
            service.reports_sales(forbidden)
        with pytest.raises(PermissionDenied):
            service.reports_returns(forbidden)
        with pytest.raises(PermissionDenied):
            service.reports_waste(forbidden)


def test_reports_intake_date_range_filtering(service, warehouse):
    today = date.today().isoformat()
    past = (date.today() - timedelta(days=365)).isoformat()
    future = (date.today() + timedelta(days=90)).isoformat()

    drug_pk = service.drugs_list(warehouse, "DRG-001")[0]["drug_id"]
    shelf_id = service.locations_suggest(warehouse, drug_pk)[0]["location_id"]
    service.stock_receive(warehouse, drug_pk, "INT-TODAY", future, 5, 12_000, "پخش گزارش", shelf_id)

    stock = service.reports_stock(warehouse)
    assert len(stock) > 0
    assert {"brand_name", "lot_number", "shelf_name", "physical_qty"} <= set(stock[0].keys())

    intake_today = service.reports_intake(warehouse, today, today)
    assert any(r["lot_number"] == "INT-TODAY" for r in intake_today)
    assert {"brand_name", "lot_number", "received_qty", "purchase_price", "supplier_name"} <= set(intake_today[0].keys())

    assert service.reports_intake(warehouse, past, past) == []


def test_reports_sales_returns_waste_date_range_filtering(service, manager, pharmacist):
    today = date.today().isoformat()
    past = (date.today() - timedelta(days=365)).isoformat()

    sales_today = service.reports_sales(pharmacist, today, today)
    assert len(sales_today) > 0
    assert {"invoice_no", "brand_name", "quantity", "unit_sale_price", "subtotal"} <= set(sales_today[0].keys())
    assert service.reports_sales(pharmacist, past, past) == []

    waste_today = service.reports_waste(pharmacist, today, today)
    assert len(waste_today) > 0
    assert {"brand_name", "lot_number", "quantity", "reason", "status"} <= set(waste_today[0].keys())
    assert service.reports_waste(pharmacist, past, past) == []

    # Create a return from an existing demo invoice line to verify reports_returns date filtering
    invoice_no = sales_today[0]["invoice_no"]
    line_id = service.sales_detail(pharmacist, invoice_no)["lines"][0]["line_id"]
    service.returns_create(pharmacist, line_id, 1, "sound", "اضافی")

    returns_today = service.reports_returns(pharmacist, today, today)
    assert len(returns_today) >= 1
    assert {"brand_name", "lot_number", "quantity", "item_condition", "outcome"} <= set(returns_today[0].keys())
    assert service.reports_returns(pharmacist, past, past) == []


def test_reports_via_http_client(client):
    assert "drugs" in client.call("dashboard")
    for cmd in (
        "reports.stock",
        "reports.expiring",
        "reports.intake",
        "reports.sales",
        "reports.returns",
        "reports.waste",
    ):
        assert isinstance(client.call(cmd), list)
