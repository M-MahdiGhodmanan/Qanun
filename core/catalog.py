"""Drug catalogue, storage-profile lookup, pricing, and substitution links."""

from __future__ import annotations

from database import days_until, today

from .base import ServiceBase
from .common import CATEGORIES, PermissionDenied, QanunError, audit, text, whole


class CatalogMixin(ServiceBase):
    """Catalogue operations shared by pharmacists, warehouse staff, and managers."""

    def drugs_list(self, actor, query="", include_inactive=False):
        """Return catalogue rows with physical and sellable stock totals.

        FR-02 treats deactivation as a soft delete: archived drugs leave the
        normal list but their history remains available through detail and
        reports. Catalogue maintenance can opt in with ``include_inactive``.
        """
        self._require(actor)
        query = (query or "").strip()
        pattern = f"%{query}%"
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT d.*, p.conditions,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.drug_id=d.drug_id AND b.status='active' AND bal.physical_qty>0),0) AS stock,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.drug_id=d.drug_id AND b.status='active' AND bal.physical_qty>0
                         AND b.expiry_date>=?),0) AS sellable_stock
                   FROM drugs d JOIN storage_profiles p ON p.profile_id=d.storage_profile_id
                   WHERE (?=1 OR d.is_active=1)
                     AND (?='' OR d.brand_name LIKE ? OR d.generic_name LIKE ?
                         OR d.drug_code LIKE ? OR d.barcode LIKE ?)
                   ORDER BY d.is_active DESC, d.brand_name""",
                (today(), 1 if include_inactive else 0, query, pattern, pattern, pattern, pattern))
            result = []
            for row in rows:
                item = dict(row)
                item["active"] = bool(row["is_active"])
                item["is_low_stock"] = row["sellable_stock"] < row["min_stock"]
                item["requires_prescription"] = row["category"] != "OTC"
                item["price_set"] = row["official_price"] is not None
                result.append(item)
            return result

    def profiles_list(self, actor):
        """List storage profiles used to constrain drug shelf compatibility."""
        self._require(actor)
        with self.db.read() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT profile_id, conditions FROM storage_profiles ORDER BY profile_id")]

    def drugs_detail(self, actor, drug_id):
        """Return one drug, its batches in FEFO order, and its alternatives."""
        self._require(actor)
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.read() as conn:
            drug = conn.execute(
                """SELECT d.*, p.conditions FROM drugs d
                   JOIN storage_profiles p ON p.profile_id=d.storage_profile_id
                   WHERE d.drug_id=?""", (drug_id,)).fetchone()
            if drug is None:
                raise QanunError("دارو پیدا نشد.")
            batches = []
            for row in conn.execute(
                    """SELECT b.*, bal.physical_qty, l.name AS shelf_name
                       FROM batches b JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       JOIN storage_locations l ON l.location_id=b.shelf_id
                       WHERE b.drug_id=? ORDER BY b.expiry_date, b.received_at, b.receipt_id""",
                    (drug_id,)):
                item = dict(row)
                item["days_left"] = days_until(row["expiry_date"])
                item["sellable"] = (row["status"] == "active" and item["days_left"] >= 0
                                    and row["physical_qty"] > 0)
                batches.append(item)
            alternatives = self._alternatives(conn, drug_id)
        return {"drug": dict(drug), "batches": batches, "alternatives": alternatives}

    def _alternatives(self, conn, drug_id):
        """Load active substitute drugs visible from the given drug in either direction."""
        rows = conn.execute(
            """SELECT DISTINCT CASE WHEN s.original_drug_id=? THEN s.alternative_drug_id
                       ELSE s.original_drug_id END AS other_id,
                   s.direction, d.brand_name, d.official_price,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.drug_id=d.drug_id AND b.status='active' AND bal.physical_qty>0
                         AND b.expiry_date>=?),0) AS stock
               FROM drug_substitutions s JOIN drugs d ON d.drug_id =
                    CASE WHEN s.original_drug_id=? THEN s.alternative_drug_id ELSE s.original_drug_id END
               WHERE d.is_active=1
                 AND ((s.original_drug_id=? AND s.direction IN ('oneWay','twoWay'))
                   OR (s.alternative_drug_id=? AND s.direction='twoWay'))
               ORDER BY d.brand_name""",
            (drug_id, today(), drug_id, drug_id, drug_id))
        return [dict(row) for row in rows]

    def drugs_create(self, actor, data):
        """Create a catalogue drug; pricing and stock controls are validated separately."""
        self._require(actor, "pharmacist")
        with self.db.transaction() as conn:
            values = self._drug_values(conn, data, None, actor)
            cursor = conn.execute(
                """INSERT INTO drugs(drug_code,barcode,brand_name,generic_name,manufacturer,dose,form,
                   category,storage_profile_id,official_price,min_stock,max_purchase_qty,is_active)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (values["drug_code"], values["barcode"], values["brand_name"], values["generic_name"],
                 values["manufacturer"], values["dose"], values["form"], values["category"],
                 values["storage_profile_id"], values["official_price"], values["min_stock"],
                 values["max_purchase_qty"], values["is_active"]))
            audit(conn, actor, "drug_create", f"ثبت دارو: {values['brand_name']}",
                  drug_id=cursor.lastrowid)
            return cursor.lastrowid

    def drugs_update(self, actor, drug_id, data):
        """Update a catalogue drug and audit price changes or archiving."""
        self._require(actor, "pharmacist")
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.transaction() as conn:
            previous = conn.execute("SELECT * FROM drugs WHERE drug_id=?", (drug_id,)).fetchone()
            if previous is None:
                raise QanunError("دارو پیدا نشد.")
            values = self._drug_values(conn, data, dict(previous), actor)
            conn.execute(
                """UPDATE drugs SET drug_code=?,barcode=?,brand_name=?,generic_name=?,manufacturer=?,
                   dose=?,form=?,category=?,storage_profile_id=?,official_price=?,min_stock=?,
                   max_purchase_qty=?,is_active=? WHERE drug_id=?""",
                (values["drug_code"], values["barcode"], values["brand_name"], values["generic_name"],
                 values["manufacturer"], values["dose"], values["form"], values["category"],
                 values["storage_profile_id"], values["official_price"], values["min_stock"],
                 values["max_purchase_qty"], values["is_active"], drug_id))
            name = values["brand_name"]
            if previous["official_price"] != values["official_price"]:
                audit(conn, actor, "price_change",
                      f"تغییر قیمت {name} از {previous['official_price']} به {values['official_price']} ریال",
                      drug_id=drug_id)
            elif previous["is_active"] and not values["is_active"]:
                audit(conn, actor, "drug_archive", f"غیرفعال‌سازی دارو: {name}", drug_id=drug_id)
            else:
                audit(conn, actor, "drug_update", f"ویرایش دارو: {name}", drug_id=drug_id)

    def _drug_values(self, conn, data, existing, actor):
        """Validate catalogue fields and enforce manager-only pricing, minimum, and cap edits."""
        values = dict(existing or {})
        values.update(data)
        values["drug_code"] = text(values.get("drug_code"), "کد دارو")
        values["barcode"] = text(values.get("barcode"), "بارکد")
        values["brand_name"] = text(values.get("brand_name"), "نام تجاری")
        values["generic_name"] = text(values.get("generic_name"), "نام ژنریک")
        values["manufacturer"] = text(values.get("manufacturer"), "شرکت سازنده")
        values["dose"] = text(values.get("dose"), "دوز")
        values["form"] = text(values.get("form"), "شکل دارویی")
        if values.get("category") not in CATEGORIES:
            raise QanunError("دسته دارو معتبر نیست.")
        profile_id = whole(values.get("storage_profile_id"), "شرایط نگهداری", 1)
        if conn.execute("SELECT 1 FROM storage_profiles WHERE profile_id=?",
                        (profile_id,)).fetchone() is None:
            raise QanunError("شرایط نگهداری پیدا نشد.")
        values["storage_profile_id"] = profile_id
        for key in ("official_price", "min_stock", "max_purchase_qty"):
            if key in data and actor["role"] != "manager":
                raise PermissionDenied("تغییر قیمت، حداقل موجودی و سقف خرید فقط در اختیار مدیر است.")
        price = values.get("official_price")
        values["official_price"] = None if price is None else whole(price, "قیمت مصوب")
        values["min_stock"] = whole(values.get("min_stock") or 0, "حداقل موجودی")
        cap = values.get("max_purchase_qty")
        values["max_purchase_qty"] = None if cap is None else whole(cap, "سقف خرید", 1)
        values["is_active"] = 1 if values.get("is_active", True) else 0
        return values

    def drugs_set_price(self, actor, drug_id, price):
        """Change the official sale price; manager-only and audited."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("تنها مدیر می‌تواند قیمت فروش را تغییر دهد.")
        drug_id = whole(drug_id, "شناسه دارو", 1)
        price = whole(price, "قیمت مصوب")
        with self.db.transaction() as conn:
            row = conn.execute("SELECT brand_name, official_price FROM drugs WHERE drug_id=?",
                               (drug_id,)).fetchone()
            if row is None:
                raise QanunError("دارو پیدا نشد.")
            conn.execute("UPDATE drugs SET official_price=? WHERE drug_id=?", (price, drug_id))
            audit(conn, actor, "price_change",
                  f"تغییر قیمت {row['brand_name']} از {row['official_price']} به {price} ریال",
                  drug_id=drug_id)

    def drugs_deactivate(self, actor, drug_id):
        """Archive a drug without deleting its historical batches."""
        self._require(actor, "pharmacist")
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.transaction() as conn:
            row = conn.execute("SELECT brand_name FROM drugs WHERE drug_id=?",
                               (drug_id,)).fetchone()
            if row is None:
                raise QanunError("دارو پیدا نشد.")
            conn.execute("UPDATE drugs SET is_active=0 WHERE drug_id=?", (drug_id,))
            audit(conn, actor, "drug_archive", f"غیرفعال‌سازی دارو: {row['brand_name']}",
                  drug_id=drug_id)

    def substitutions_list(self, actor, drug_id):
        """List substitutions visible from a drug in the requested direction."""
        self._require(actor)
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT s.original_drug_id, s.alternative_drug_id, s.direction,
                   CASE WHEN s.original_drug_id=? THEN s.alternative_drug_id ELSE s.original_drug_id END AS other_id,
                   d.brand_name AS other_name
                   FROM drug_substitutions s JOIN drugs d ON d.drug_id =
                        CASE WHEN s.original_drug_id=? THEN s.alternative_drug_id ELSE s.original_drug_id END
                   WHERE s.original_drug_id=? OR (s.alternative_drug_id=? AND s.direction='twoWay')""",
                (drug_id, drug_id, drug_id, drug_id))
            return [dict(row) for row in rows]

    def substitutions_set(self, actor, original_drug_id, alternative_drug_id, direction):
        """Replace any existing link before storing a one-way or two-way substitution."""
        self._require(actor, "pharmacist")
        original_drug_id = whole(original_drug_id, "داروی اصلی", 1)
        alternative_drug_id = whole(alternative_drug_id, "داروی جایگزین", 1)
        if original_drug_id == alternative_drug_id:
            raise QanunError("دارو نمی‌تواند جایگزین خودش باشد.")
        if direction not in ("oneWay", "twoWay"):
            raise QanunError("نوع جایگزینی معتبر نیست.")
        with self.db.transaction() as conn:
            for drug in (original_drug_id, alternative_drug_id):
                row = conn.execute("SELECT is_active FROM drugs WHERE drug_id=?", (drug,)).fetchone()
                if row is None:
                    raise QanunError("دارو پیدا نشد.")
                if not row["is_active"]:
                    raise QanunError("امکان تعریف جایگزین برای داروی غیرفعال وجود ندارد.")
            conn.execute(
                """DELETE FROM drug_substitutions WHERE
                   (original_drug_id=? AND alternative_drug_id=?)
                   OR (original_drug_id=? AND alternative_drug_id=?)""",
                (original_drug_id, alternative_drug_id, alternative_drug_id, original_drug_id))
            conn.execute(
                "INSERT INTO drug_substitutions(original_drug_id,alternative_drug_id,direction) VALUES (?,?,?)",
                (original_drug_id, alternative_drug_id, direction))
            audit(conn, actor, "substitution_set",
                  f"تعریف جایگزینی {original_drug_id} و {alternative_drug_id} ({direction})",
                  drug_id=original_drug_id)

    def substitutions_remove(self, actor, original_drug_id, alternative_drug_id):
        """Remove a substitution link in either direction."""
        self._require(actor, "pharmacist")
        with self.db.transaction() as conn:
            conn.execute(
                """DELETE FROM drug_substitutions WHERE
                   (original_drug_id=? AND alternative_drug_id=?)
                   OR (original_drug_id=? AND alternative_drug_id=?)""",
                (original_drug_id, alternative_drug_id, alternative_drug_id, original_drug_id))
            audit(conn, actor, "substitution_remove", "حذف جایگزینی دارو",
                  drug_id=original_drug_id)
