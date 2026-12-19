"""Waste request, approval, and direct waste operations."""

from __future__ import annotations

from database import now_text

from .base import ServiceBase
from .common import PermissionDenied, QanunError, audit, text, whole


class WasteMixin(ServiceBase):
    """Waste approval workflow and stock-safety checks."""

    def waste_list(self, actor):
        """List waste requests with submitter and finalizer names."""
        self._require(actor, "pharmacist")
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT w.*, d.brand_name, b.lot_number, u.full_name AS submitted_name,
                   m.full_name AS finalized_name
                   FROM waste_records w JOIN batches b ON b.receipt_id=w.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id
                   JOIN users u ON u.user_id=w.submitted_by
                   LEFT JOIN users m ON m.user_id=w.finalized_by
                   ORDER BY w.status='final', w.recorded_at DESC""")
            return [dict(row) for row in rows]

    def waste_request(self, actor, receipt_id, quantity, reason):
        """Create a pending waste request without deducting stock yet."""
        self._require(actor, "pharmacist", allow_manager=False)
        if actor["role"] != "pharmacist":
            raise PermissionDenied("درخواست ضایعات فقط توسط داروساز ثبت می‌شود.")
        receipt_id = whole(receipt_id, "شناسه سری", 1)
        quantity = whole(quantity, "تعداد", 1)
        reason = text(reason, "دلیل ضایعات")
        when = now_text()
        with self.db.transaction() as conn:
            row = conn.execute(
                """SELECT b.*, bal.physical_qty, d.brand_name FROM batches b
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id WHERE b.receipt_id=?""",
                (receipt_id,)).fetchone()
            if row is None:
                raise QanunError("سری پیدا نشد.")
            if quantity > row["physical_qty"]:
                raise QanunError("موجودی این سری کافی نیست.")
            conn.execute(
                """INSERT INTO waste_records(receipt_id,submitted_by,quantity,reason,status,recorded_at)
                   VALUES (?,?,?,?,'pending',?)""",
                (receipt_id, actor["user_id"], quantity, reason, when))
            audit(conn, actor, "waste_request",
                  f"درخواست ضایعات {quantity} واحد {row['brand_name']}",
                  receipt_id=receipt_id, drug_id=row["drug_id"], delta=0, when=when)

    def waste_finalize(self, actor, waste_id):
        """Finalize pending waste after rechecking physical balance; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("تأیید ضایعات فقط در اختیار مدیر است.")
        waste_id = whole(waste_id, "شناسه ضایعات", 1)
        when = now_text()
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM waste_records WHERE waste_id=?",
                               (waste_id,)).fetchone()
            if row is None or row["status"] != "pending":
                raise QanunError("درخواست ضایعات در انتظار تأیید پیدا نشد.")
            if row["source_return_id"] is None:
                balance = conn.execute(
                    "SELECT physical_qty FROM batch_balances WHERE receipt_id=?",
                    (row["receipt_id"],)).fetchone()
                if balance is None or balance["physical_qty"] < row["quantity"]:
                    raise QanunError("موجودی این سری برای ثبت ضایعات کافی نیست.")
            conn.execute(
                "UPDATE waste_records SET status='final', finalized_by=?, finalized_at=? WHERE waste_id=?",
                (actor["user_id"], when, waste_id))
            delta = 0 if row["source_return_id"] else -row["quantity"]
            audit(conn, actor, "waste_final",
                  f"تأیید ضایعات {row['quantity']} واحد", receipt_id=row["receipt_id"],
                  delta=delta, when=when)

    def waste_create(self, actor, receipt_id, quantity, reason):
        """Create a finalized direct waste entry and deduct stock; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ثبت مستقیم ضایعات فقط در اختیار مدیر است.")
        receipt_id = whole(receipt_id, "شناسه سری", 1)
        quantity = whole(quantity, "تعداد", 1)
        reason = text(reason, "دلیل ضایعات")
        when = now_text()
        with self.db.transaction() as conn:
            row = conn.execute(
                """SELECT b.drug_id, bal.physical_qty, d.brand_name FROM batches b
                   JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN drugs d ON d.drug_id=b.drug_id WHERE b.receipt_id=?""",
                (receipt_id,)).fetchone()
            if row is None:
                raise QanunError("سری پیدا نشد.")
            if quantity > row["physical_qty"]:
                raise QanunError("موجودی این سری کافی نیست.")
            conn.execute(
                """INSERT INTO waste_records(receipt_id,submitted_by,finalized_by,quantity,reason,
                   status,recorded_at,finalized_at) VALUES (?,?,?,?,?,'final',?,?)""",
                (receipt_id, actor["user_id"], actor["user_id"], quantity, reason, when, when))
            audit(conn, actor, "waste_create",
                  f"ثبت ضایعات {quantity} واحد {row['brand_name']}: {reason}",
                  receipt_id=receipt_id, drug_id=row["drug_id"], delta=-quantity, when=when)
