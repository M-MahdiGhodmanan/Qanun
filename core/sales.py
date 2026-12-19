"""Sales, FEFO planning, invoices, patient privacy, and customer returns."""

from __future__ import annotations

from datetime import date, timedelta

from database import now_text, today

from .base import ServiceBase
from .common import PermissionDenied, QanunError, StockShortage, audit, whole


class SalesMixin(ServiceBase):
    """Transactional sales and returns with per-patient data isolation."""

    def _plan_sale(self, conn, items, issued_at):
        """Allocate sale lines by manual batch or FEFO inside the caller transaction."""
        if not isinstance(items, list) or not items:
            raise QanunError("سبد فروش خالی است.")
        lines = []
        totals = {}
        allocated = {}
        for item in items:
            drug_id = whole(item.get("drug_id"), "شناسه دارو", 1)
            quantity = whole(item.get("quantity"), "تعداد", 1)
            drug = conn.execute("SELECT * FROM drugs WHERE drug_id=?", (drug_id,)).fetchone()
            if drug is None or not drug["is_active"]:
                raise QanunError("داروی انتخاب‌شده فعال نیست.")
            if drug["official_price"] is None:
                raise QanunError(f"قیمت فروش {drug['brand_name']} هنوز تعیین نشده است.")
            prescription = (item.get("prescription_no") or "").strip() or None
            if drug["category"] != "OTC" and prescription is None:
                raise QanunError(f"شماره نسخه برای {drug['brand_name']} الزامی است.")
            totals[drug_id] = totals.get(drug_id, 0) + quantity
            manual = item.get("receipt_id")
            if manual:
                batch = conn.execute(
                    """SELECT b.*, bal.physical_qty, l.name AS shelf_name FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       JOIN storage_locations l ON l.location_id=b.shelf_id
                       WHERE b.receipt_id=? AND b.drug_id=?""",
                    (whole(manual, "شناسه سری", 1), drug_id)).fetchone()
                available = (batch["physical_qty"] - allocated.get(batch["receipt_id"], 0)
                             if batch is not None else 0)
                if (batch is None or batch["status"] != "active"
                        or batch["expiry_date"] < issued_at[:10]
                        or available < quantity):
                    raise StockShortage(
                        f"سری انتخاب‌شده برای {drug['brand_name']} موجودی کافی ندارد.",
                        self._alternatives(conn, drug_id))
                taken = [{"receipt_id": batch["receipt_id"], "shelf_id": batch["shelf_id"],
                          "shelf_name": batch["shelf_name"], "quantity": quantity,
                          "selection_mode": "manual", "drug_id": drug_id,
                          "drug_name": drug["brand_name"]}]
            else:
                rows = conn.execute(
                    """SELECT b.receipt_id, b.shelf_id, l.name AS shelf_name, bal.physical_qty
                       FROM batches b JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       JOIN storage_locations l ON l.location_id=b.shelf_id
                       WHERE b.drug_id=? AND b.status='active' AND bal.physical_qty>0
                         AND b.expiry_date>=?
                       ORDER BY b.expiry_date, b.received_at, b.receipt_id""",
                    (drug_id, issued_at[:10]))
                taken = []
                remaining = quantity
                for row in rows:
                    if remaining == 0:
                        break
                    available = row["physical_qty"] - allocated.get(row["receipt_id"], 0)
                    if available <= 0:
                        continue
                    take = min(remaining, available)
                    taken.append({"receipt_id": row["receipt_id"], "shelf_id": row["shelf_id"],
                                  "shelf_name": row["shelf_name"], "quantity": take,
                                  "selection_mode": "FEFO", "drug_id": drug_id,
                                  "drug_name": drug["brand_name"]})
                    remaining -= take
                if remaining:
                    raise StockShortage(
                        f"موجودی قابل فروش {drug['brand_name']} کافی نیست ({remaining} واحد کم است).",
                        self._alternatives(conn, drug_id))
            for line in taken:
                allocated[line["receipt_id"]] = allocated.get(line["receipt_id"], 0) + line["quantity"]
                line["unit_sale_price"] = drug["official_price"]
                line["prescription_no"] = prescription
                lines.append(line)
        for drug_id, total in totals.items():
            drug = conn.execute("SELECT brand_name, max_purchase_qty FROM drugs WHERE drug_id=?",
                               (drug_id,)).fetchone()
            if drug["max_purchase_qty"] is not None and total > drug["max_purchase_qty"]:
                raise QanunError(
                    f"سقف خرید {drug['brand_name']} برابر {drug['max_purchase_qty']} عدد است.")
        return lines

    def sales_quote(self, actor, items, national_id=None):
        """Preview a sale without reserving stock and return structured shortage alternatives."""
        self._require(actor, "pharmacist")
        try:
            with self.db.read() as conn:
                lines = self._plan_sale(conn, items, now_text())
        except StockShortage as error:
            return {"ok": False, "message": str(error), "alternatives": error.alternatives}
        total = sum(line["quantity"] * line["unit_sale_price"] for line in lines)
        return {"ok": True, "lines": lines, "total": total}

    def sales_commit(self, actor, items, national_id=None):
        """Commit a sale atomically, allocate batches, and audit every stock movement."""
        self._require(actor, "pharmacist")
        issued_at = now_text()
        with self.db.transaction() as conn:
            lines = self._plan_sale(conn, items, issued_at)
            patient_id = None
            if national_id:
                patient_id = self._patient(conn, national_id)
            prefix = "INV-" + issued_at[:10].replace("-", "")
            number = conn.execute(
                "SELECT COUNT(*) FROM sales_invoices WHERE invoice_no LIKE ?",
                (prefix + "%",)).fetchone()[0] + 1
            invoice_no = f"{prefix}-{number:04d}"
            while conn.execute("SELECT 1 FROM sales_invoices WHERE invoice_no=?",
                               (invoice_no,)).fetchone():
                number += 1
                invoice_no = f"{prefix}-{number:04d}"
            conn.execute(
                "INSERT INTO sales_invoices(invoice_no,issued_at,issued_by,patient_id) VALUES (?,?,?,?)",
                (invoice_no, issued_at, actor["user_id"], patient_id))
            for line in lines:
                conn.execute(
                    """INSERT INTO invoice_lines(invoice_no,receipt_id,shelf_at_sale_id,quantity,
                       unit_sale_price,prescription_no,selection_mode) VALUES (?,?,?,?,?,?,?)""",
                    (invoice_no, line["receipt_id"], line["shelf_id"], line["quantity"],
                     line["unit_sale_price"], line["prescription_no"], line["selection_mode"]))
                manual = "، انتخاب دستی سری" if line["selection_mode"] == "manual" else ""
                audit(conn, actor, "sale",
                      f"فروش {line['quantity']} واحد {line['drug_name']} در فاکتور {invoice_no}{manual}",
                      receipt_id=line["receipt_id"], drug_id=line["drug_id"],
                      delta=-line["quantity"], when=issued_at)
            total = sum(line["quantity"] * line["unit_sale_price"] for line in lines)
            return {"invoice_no": invoice_no, "total": total, "lines": lines}

    def _patient(self, conn, national_id):
        """Resolve or create the patient row referenced by a sale."""
        national_id = str(national_id).strip()
        if len(national_id) != 10 or not national_id.isdigit():
            raise QanunError("کد ملی باید ده رقم باشد.")
        row = conn.execute("SELECT * FROM users WHERE role='patient' AND national_id=?",
                           (national_id,)).fetchone()
        if row:
            return row["user_id"]
        conn.execute("INSERT INTO users(role,national_id) VALUES ('patient',?)", (national_id,))
        return conn.execute("SELECT user_id FROM users WHERE national_id=?",
                            (national_id,)).fetchone()[0]

    def sales_invoices(self, actor, date_from=None, date_to=None):
        """List invoices; patients see only their own records."""
        self._require(actor, allow_patient=True)
        if date_from is None:
            date_from = ("0001-01-01" if actor["role"] == "patient"
                         else (date.today() - timedelta(days=30)).isoformat())
        date_to = date_to or today()
        clause = "" if actor["role"] != "patient" else " AND h.patient_id=?"
        params = [date_from, date_to] + ([actor["user_id"]] if clause else [])
        with self.db.read() as conn:
            rows = conn.execute(
                f"""SELECT h.invoice_no, h.issued_at, u.full_name AS issuer,
                    p.national_id AS patient_national_id,
                    COALESCE((SELECT SUM(l.quantity*l.unit_sale_price) FROM invoice_lines l
                              WHERE l.invoice_no=h.invoice_no),0) AS total
                    FROM sales_invoices h JOIN users u ON u.user_id=h.issued_by
                    LEFT JOIN users p ON p.user_id=h.patient_id
                    WHERE substr(h.issued_at,1,10) BETWEEN ? AND ?{clause}
                    ORDER BY h.issued_at DESC, h.invoice_no DESC""", params)
            return [dict(row) for row in rows]

    def sales_detail(self, actor, invoice_no):
        """Return an invoice with role-specific patient privacy filtering."""
        self._require(actor, allow_patient=True)
        with self.db.read() as conn:
            header = conn.execute(
                """SELECT h.*, u.full_name AS issuer, p.national_id AS patient_national_id
                   FROM sales_invoices h JOIN users u ON u.user_id=h.issued_by
                   LEFT JOIN users p ON p.user_id=h.patient_id WHERE h.invoice_no=?""",
                (invoice_no,)).fetchone()
            if header is None:
                raise QanunError("فاکتور پیدا نشد.")
            if actor["role"] == "patient" and header["patient_id"] != actor["user_id"]:
                raise PermissionDenied("این فاکتور به شما تعلق ندارد.")
            rows = conn.execute(
                """SELECT l.line_id, l.receipt_id, l.quantity, l.unit_sale_price, l.prescription_no,
                   l.selection_mode, b.lot_number, b.expiry_date, d.brand_name, d.drug_code,
                   s.name AS shelf_name,
                   l.quantity - COALESCE((SELECT SUM(r.quantity) FROM customer_returns r
                                          WHERE r.line_id=l.line_id),0) AS returnable
                   FROM invoice_lines l JOIN batches b ON b.receipt_id=l.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN storage_locations s ON s.location_id=l.shelf_at_sale_id
                   WHERE l.invoice_no=? ORDER BY l.line_id""", (invoice_no,))
            lines = [dict(row) for row in rows]
        total = sum(line["quantity"] * line["unit_sale_price"] for line in lines)
        header = dict(header)
        if actor["role"] == "patient":
            header = {key: header[key] for key in
                      ("invoice_no", "issued_at", "issuer", "patient_national_id")}
            lines = [{key: line[key] for key in ("brand_name", "quantity", "unit_sale_price")}
                     for line in lines]
        return {"header": header, "lines": lines, "total": total}

    def returns_create(self, actor, line_id, quantity, item_condition, reason=None):
        """Restock sound unexpired returns; route damaged or expired items to waste workflow."""
        self._require(actor, "pharmacist")
        line_id = whole(line_id, "شناسه قلم", 1)
        quantity = whole(quantity, "تعداد", 1)
        if item_condition not in ("sound", "damaged"):
            raise QanunError("وضعیت داروی مرجوعی معتبر نیست.")
        reason = (reason or "").strip() or None
        when = now_text()
        with self.db.transaction() as conn:
            row = conn.execute(
                """SELECT l.*, b.expiry_date, b.drug_id, d.brand_name,
                   l.quantity - COALESCE((SELECT SUM(r.quantity) FROM customer_returns r
                                          WHERE r.line_id=l.line_id),0) AS remaining
                   FROM invoice_lines l JOIN batches b ON b.receipt_id=l.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id WHERE l.line_id=?""",
                (line_id,)).fetchone()
            if row is None:
                raise QanunError("قلم فاکتور پیدا نشد.")
            if quantity > row["remaining"]:
                raise QanunError("تعداد مرجوعی بیش از مقدار قابل بازگشت است.")
            restock = item_condition == "sound" and row["expiry_date"] >= today()
            outcome = "restock" if restock else "waste"
            if outcome == "waste" and not reason:
                raise QanunError("برای ثبت ضایعات دلیل را وارد کنید.")
            cursor = conn.execute(
                """INSERT INTO customer_returns(line_id,recorded_by,quantity,item_condition,outcome,
                   recorded_at,reason) VALUES (?,?,?,?,?,?,?)""",
                (line_id, actor["user_id"], quantity, item_condition, outcome, when, reason))
            return_id = cursor.lastrowid
            if outcome == "waste":
                if actor["role"] == "manager":
                    conn.execute(
                        """INSERT INTO waste_records(receipt_id,source_return_id,submitted_by,
                           finalized_by,quantity,reason,status,recorded_at,finalized_at)
                           VALUES (?,?,?,?,?,?,'final',?,?)""",
                        (row["receipt_id"], return_id, actor["user_id"], actor["user_id"],
                         quantity, reason, when, when))
                else:
                    conn.execute(
                        """INSERT INTO waste_records(receipt_id,source_return_id,submitted_by,
                           quantity,reason,status,recorded_at) VALUES (?,?,?,?,?,'pending',?)""",
                        (row["receipt_id"], return_id, actor["user_id"], quantity, reason, when))
            audit(conn, actor, "return",
                  f"مرجوعی {quantity} واحد {row['brand_name']} ({item_condition})",
                  receipt_id=row["receipt_id"], drug_id=row["drug_id"],
                  delta=quantity if restock else 0, when=when)
            return {"outcome": outcome, "return_id": return_id}
