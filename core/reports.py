"""Dashboard aggregates, operational reports, and audit history."""

from __future__ import annotations

from datetime import date, timedelta

from database import days_until, today

from .base import ServiceBase
from .common import PermissionDenied, QanunError, whole


class ReportsMixin(ServiceBase):
    """Read-only operational summaries and manager-only audit history."""

    def dashboard(self, actor):
        """Aggregate active drugs, units, expiry alerts, low stock, and pending waste."""
        self._require(actor)
        with self.db.read() as conn:
            drugs = conn.execute("SELECT COUNT(*) FROM drugs WHERE is_active=1").fetchone()[0]
            units = conn.execute(
                """SELECT COALESCE(SUM(bal.physical_qty),0) FROM batches b
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   WHERE b.status='active' AND bal.physical_qty>0""").fetchone()[0]
            near = conn.execute(
                """SELECT d.brand_name, b.lot_number, b.expiry_date, bal.physical_qty, l.name AS shelf_name
                   FROM batches b JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN storage_locations l ON l.location_id=b.shelf_id
                   WHERE b.status='active' AND bal.physical_qty>0 AND b.expiry_date <= ?
                   ORDER BY b.expiry_date""",
                ((date.today() + timedelta(days=60)).isoformat(),))
            low_rows = []
            for row in conn.execute(
                    """SELECT d.brand_name, d.min_stock,
                       COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                           JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                           WHERE b.drug_id=d.drug_id AND b.status='active' AND bal.physical_qty>0
                             AND b.expiry_date>=?),0) AS stock
                       FROM drugs d WHERE d.is_active=1 ORDER BY d.brand_name""", (today(),)):
                if row["stock"] < row["min_stock"]:
                    low_rows.append(dict(row))
            pending = conn.execute(
                "SELECT COUNT(*) FROM waste_records WHERE status='pending'").fetchone()[0]
        near_rows = []
        for row in near:
            item = dict(row)
            item["days_left"] = days_until(row["expiry_date"])
            near_rows.append(item)
        return {"drugs": drugs, "units": units, "near": near_rows, "low": low_rows,
                "pending_waste": pending}

    def reports_stock(self, actor):
        """Report all positive batch balances with shelf and purchase price."""
        self._require(actor, "warehouseKeeper")
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT d.brand_name, b.lot_number, l.name AS shelf_name, b.expiry_date,
                   bal.physical_qty, b.purchase_price
                   FROM batches b JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN storage_locations l ON l.location_id=b.shelf_id
                   WHERE bal.physical_qty>0 ORDER BY d.brand_name, b.expiry_date""")
            return [dict(row) for row in rows]

    def reports_expiring(self, actor, days=60):
        """List active batches expiring within the requested day window."""
        self._require(actor, "warehouseKeeper")
        days = whole(days, "بازه", 0)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT d.brand_name, b.lot_number, l.name AS shelf_name, b.expiry_date,
                   bal.physical_qty
                   FROM batches b JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN storage_locations l ON l.location_id=b.shelf_id
                   WHERE bal.physical_qty>0 AND b.status='active' AND b.expiry_date <= ?
                   ORDER BY b.expiry_date""",
                ((date.today() + timedelta(days=days)).isoformat(),))
            result = []
            for row in rows:
                item = dict(row)
                # Use the same local-calendar calculation as dashboard() and
                # stock_batches() so a displayed day count never drifts by one.
                item["days_left"] = days_until(row["expiry_date"])
                result.append(item)
            return result

    def reports_intake(self, actor, date_from=None, date_to=None):
        """Report stock receipts in an inclusive date range."""
        self._require(actor, "warehouseKeeper")
        date_from = date_from or (date.today() - timedelta(days=30)).isoformat()
        date_to = date_to or today()
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT b.received_at, d.brand_name, b.lot_number, b.received_qty,
                   b.purchase_price, b.supplier_name, u.full_name AS receiver
                   FROM batches b JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN users u ON u.user_id=b.received_by
                   WHERE substr(b.received_at,1,10) BETWEEN ? AND ?
                   ORDER BY b.received_at DESC""", (date_from, date_to))
            return [dict(row) for row in rows]

    def reports_sales(self, actor, date_from=None, date_to=None):
        """Report sold invoice lines in an inclusive date range."""
        self._require(actor, "pharmacist")
        date_from = date_from or (date.today() - timedelta(days=30)).isoformat()
        date_to = date_to or today()
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT h.invoice_no, h.issued_at, d.brand_name, l.quantity, l.unit_sale_price,
                   l.quantity*l.unit_sale_price AS subtotal, u.full_name AS issuer
                   FROM sales_invoices h JOIN invoice_lines l ON l.invoice_no=h.invoice_no
                   JOIN batches b ON b.receipt_id=l.receipt_id JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN users u ON u.user_id=h.issued_by
                   WHERE substr(h.issued_at,1,10) BETWEEN ? AND ?
                   ORDER BY h.issued_at DESC, l.line_id""", (date_from, date_to))
            return [dict(row) for row in rows]

    def reports_returns(self, actor, date_from=None, date_to=None):
        """Report customer returns in an inclusive date range."""
        self._require(actor, "pharmacist")
        date_from = date_from or (date.today() - timedelta(days=30)).isoformat()
        date_to = date_to or today()
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT r.recorded_at, d.brand_name, b.lot_number, r.quantity, r.item_condition,
                   r.outcome, r.reason, u.full_name AS recorder
                   FROM customer_returns r JOIN invoice_lines l ON l.line_id=r.line_id
                   JOIN batches b ON b.receipt_id=l.receipt_id JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN users u ON u.user_id=r.recorded_by
                   WHERE substr(r.recorded_at,1,10) BETWEEN ? AND ?
                   ORDER BY r.recorded_at DESC""", (date_from, date_to))
            return [dict(row) for row in rows]

    def reports_waste(self, actor, date_from=None, date_to=None):
        """Report waste records in an inclusive date range."""
        self._require(actor, "pharmacist")
        date_from = date_from or (date.today() - timedelta(days=30)).isoformat()
        date_to = date_to or today()
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT w.recorded_at, d.brand_name, b.lot_number, w.quantity, w.reason,
                   w.status, u.full_name AS submitter, m.full_name AS finalizer
                   FROM waste_records w JOIN batches b ON b.receipt_id=w.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id JOIN users u ON u.user_id=w.submitted_by
                   LEFT JOIN users m ON m.user_id=w.finalized_by
                   WHERE substr(w.recorded_at,1,10) BETWEEN ? AND ?
                   ORDER BY w.recorded_at DESC""", (date_from, date_to))
            return [dict(row) for row in rows]

    def audit_list(self, actor):
        """Return the latest 500 audit events; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("سابقهٔ عملیات فقط برای مدیر است.")
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT e.occurred_at, u.full_name AS actor, e.operation_type, e.description,
                   e.quantity_delta, d.brand_name, b.lot_number
                   FROM audit_events e JOIN users u ON u.user_id=e.actor_id
                   LEFT JOIN drugs d ON d.drug_id=e.drug_id
                   LEFT JOIN batches b ON b.receipt_id=e.receipt_id
                   ORDER BY e.event_id DESC LIMIT 500""")
            return [dict(row) for row in rows]
