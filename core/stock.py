"""Batch receipts, stock visibility, and non-sale stock exits."""

from __future__ import annotations

from datetime import date

from database import days_until, now_text, today

from .base import ServiceBase
from .common import QanunError, audit, text, whole


class StockMixin(ServiceBase):
    """Inventory intake and withdrawal rules, including FEFO allocation."""

    def stock_receive(self, actor, drug_id, lot_number, expiry_date, quantity, purchase_price,
                      supplier, shelf_id):
        """Record a new batch after checking active drug, future expiry, and compatible shelf."""
        self._require(actor, "warehouseKeeper")
        drug_id = whole(drug_id, "شناسه دارو", 1)
        shelf_id = whole(shelf_id, "شناسه قفسه", 1)
        lot_number = text(lot_number, "شماره سری")
        quantity = whole(quantity, "تعداد", 1)
        purchase_price = whole(purchase_price, "قیمت خرید")
        supplier = text(supplier, "نام تأمین‌کننده")
        try:
            expiry = date.fromisoformat(text(expiry_date, "تاریخ انقضا"))
        except ValueError:
            raise QanunError("تاریخ انقضا را به شکل سال-ماه-روز وارد کنید.") from None
        if expiry < date.today():
            raise QanunError("سری منقضی قابل ورود به انبار نیست.")
        with self.db.transaction() as conn:
            drug = conn.execute("SELECT * FROM drugs WHERE drug_id=?", (drug_id,)).fetchone()
            if drug is None or not drug["is_active"]:
                raise QanunError("برای ورود انبار یک داروی فعال انتخاب کنید.")
            if conn.execute("SELECT 1 FROM compatible_shelves WHERE drug_id=? AND shelf_id=?",
                            (drug_id, shelf_id)).fetchone() is None:
                raise QanunError("قفسهٔ انتخاب‌شده با شرایط نگهداری دارو سازگار نیست.")
            cursor = conn.execute(
                """INSERT INTO batches(drug_id,shelf_id,received_by,lot_number,received_at,expiry_date,
                   received_qty,purchase_price,supplier_name) VALUES (?,?,?,?,?,?,?,?,?)""",
                (drug_id, shelf_id, actor["user_id"], lot_number, now_text(), expiry.isoformat(),
                 quantity, purchase_price, supplier))
            receipt_id = cursor.lastrowid
            audit(conn, actor, "receipt",
                  f"ورود {quantity} واحد {drug['brand_name']}، سری {lot_number} از {supplier}",
                  receipt_id=receipt_id, drug_id=drug_id, delta=quantity)
        warning = "سری نزدیک به انقضا است." if (expiry - date.today()).days <= 60 else None
        return {"receipt_id": receipt_id, "warning": warning}

    def stock_batches(self, actor, drug_id):
        """Return batch balances in FEFO order with sellability flags."""
        self._require(actor)
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT b.*, bal.physical_qty, l.name AS shelf_name
                   FROM batches b JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                   JOIN storage_locations l ON l.location_id=b.shelf_id
                   WHERE b.drug_id=? ORDER BY b.expiry_date, b.received_at, b.receipt_id""",
                (drug_id,))
            result = []
            for row in rows:
                item = dict(row)
                item["days_left"] = days_until(row["expiry_date"])
                item["sellable"] = (row["status"] == "active" and item["days_left"] >= 0
                                    and row["physical_qty"] > 0)
                result.append(item)
            return result

    def stock_exit(self, actor, receipt_id=None, quantity=None, reason=None,
                   exit_type="مصرف داخلی", drug_id=None):
        """Record a non-sale exit using a chosen batch or FEFO allocation."""
        self._require(actor, "warehouseKeeper")
        quantity = whole(quantity, "تعداد", 1)
        reason = text(reason, "دلیل خروج")
        exit_type = text(exit_type, "نوع خروج")
        if "ضایعات" in exit_type:
            raise QanunError("ثبت ضایعات فقط از مسیر مرجوعی و ضایعات انجام می‌شود.")
        when = now_text()
        with self.db.transaction() as conn:
            if receipt_id is not None:
                receipt_id = whole(receipt_id, "شناسه سری", 1)
                row = conn.execute(
                    """SELECT b.*, bal.physical_qty, d.brand_name, d.is_active FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       JOIN drugs d ON d.drug_id=b.drug_id WHERE b.receipt_id=?""",
                    (receipt_id,)).fetchone()
                if row is None:
                    raise QanunError("سری پیدا نشد.")
                if not row["is_active"]:
                    raise QanunError("خروج از سری داروی غیرفعال مجاز نیست.")
                if row["status"] != "active" or row["expiry_date"] < today():
                    raise QanunError("خروج از سری غیرفعال یا منقضی مجاز نیست.")
                if quantity > row["physical_qty"]:
                    raise QanunError("موجودی این سری کافی نیست.")
                taken = [{"receipt_id": row["receipt_id"], "drug_id": row["drug_id"],
                          "brand_name": row["brand_name"], "quantity": quantity,
                          "selection_mode": "manual"}]
            else:
                drug_id = whole(drug_id, "شناسه دارو", 1)
                drug = conn.execute("SELECT brand_name, is_active FROM drugs WHERE drug_id=?",
                                    (drug_id,)).fetchone()
                if drug is None:
                    raise QanunError("دارو پیدا نشد.")
                if not drug["is_active"]:
                    raise QanunError("خروج از سری داروی غیرفعال مجاز نیست.")
                rows = conn.execute(
                    """SELECT b.receipt_id, b.drug_id, bal.physical_qty
                       FROM batches b JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.drug_id=? AND b.status='active' AND bal.physical_qty>0
                         AND b.expiry_date>=?
                       ORDER BY b.expiry_date, b.received_at, b.receipt_id""",
                    (drug_id, today())).fetchall()
                taken = []
                remaining = quantity
                for row in rows:
                    if remaining == 0:
                        break
                    take = min(remaining, row["physical_qty"])
                    taken.append({"receipt_id": row["receipt_id"], "drug_id": row["drug_id"],
                                  "brand_name": drug["brand_name"], "quantity": take,
                                  "selection_mode": "FEFO"})
                    remaining -= take
                if remaining:
                    raise QanunError(f"موجودی قابل خروج {drug['brand_name']} کافی نیست "
                                     f"({remaining} واحد کم است).")
            for row in taken:
                conn.execute(
                    """INSERT INTO non_sale_exits(receipt_id,recorded_by,exit_type,quantity,reason,
                       recorded_at,selection_mode) VALUES (?,?,?,?,?,?,?)""",
                    (row["receipt_id"], actor["user_id"], exit_type, row["quantity"], reason,
                     when, row["selection_mode"]))
                mode = "دستی" if row["selection_mode"] == "manual" else "FEFO"
                audit(conn, actor, "non_sale_exit",
                      f"خروج {row['quantity']} واحد {row['brand_name']} ({exit_type}، {mode}): {reason}",
                      receipt_id=row["receipt_id"], drug_id=row["drug_id"],
                      delta=-row["quantity"], when=when)
