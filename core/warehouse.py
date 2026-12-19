"""Storage locations and compatible shelf movement."""

from __future__ import annotations

from .base import ServiceBase
from .common import QanunError, audit, text, whole


class WarehouseMixin(ServiceBase):
    """Warehouse layout operations guarded by storage-profile compatibility."""

    def locations_list(self, actor):
        """List storage locations with occupied units and accepted profiles."""
        self._require(actor)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT l.*,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.shelf_id=l.location_id AND bal.physical_qty>0),0) AS units,
                   (SELECT group_concat(lp.profile_id) FROM location_profiles lp
                       WHERE lp.location_id=l.location_id) AS profile_ids
                   FROM storage_locations l ORDER BY l.kind, l.name""")
            return [dict(row) for row in rows]

    def locations_create(self, actor, name, kind="shelf", description="", profile_ids=None):
        """Create a warehouse, section, or shelf with optional storage profiles."""
        self._require(actor, "warehouseKeeper")
        name = text(name, "نام محل")
        if kind not in ("warehouse", "section", "shelf"):
            raise QanunError("نوع محل معتبر نیست.")
        profile_ids = [whole(item, "شرایط نگهداری", 1) for item in (profile_ids or [])]
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO storage_locations(name,kind,description) VALUES (?,?,?)",
                (name, kind, (description or "").strip()))
            for profile_id in profile_ids:
                if conn.execute("SELECT 1 FROM storage_profiles WHERE profile_id=?",
                                (profile_id,)).fetchone():
                    conn.execute("INSERT INTO location_profiles(location_id,profile_id) VALUES (?,?)",
                                 (cursor.lastrowid, profile_id))
            audit(conn, actor, "location_create", f"ثبت محل: {name}")
            return cursor.lastrowid

    def locations_suggest(self, actor, drug_id):
        """Suggest compatible shelves ordered by current load."""
        self._require(actor)
        drug_id = whole(drug_id, "شناسه دارو", 1)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT l.location_id, l.name,
                   COALESCE((SELECT SUM(bal.physical_qty) FROM batches b
                       JOIN batch_balances bal ON bal.receipt_id=b.receipt_id
                       WHERE b.shelf_id=l.location_id AND bal.physical_qty>0),0) AS units
                   FROM storage_locations l
                   JOIN location_profiles lp ON lp.location_id=l.location_id
                   WHERE l.kind='shelf' AND lp.profile_id=
                         (SELECT storage_profile_id FROM drugs WHERE drug_id=?)
                   ORDER BY units, l.location_id""", (drug_id,))
            result = []
            for row in rows:
                item = dict(row)
                item["is_empty"] = row["units"] == 0
                result.append(item)
            return result

    def locations_move_batch(self, actor, receipt_id, shelf_id):
        """Move a batch only to a shelf compatible with the drug storage profile."""
        self._require(actor, "warehouseKeeper")
        receipt_id = whole(receipt_id, "شناسه سری", 1)
        shelf_id = whole(shelf_id, "شناسه قفسه", 1)
        with self.db.transaction() as conn:
            batch = conn.execute("SELECT * FROM batches WHERE receipt_id=?",
                                 (receipt_id,)).fetchone()
            if batch is None:
                raise QanunError("سری پیدا نشد.")
            if conn.execute("SELECT 1 FROM compatible_shelves WHERE drug_id=? AND shelf_id=?",
                            (batch["drug_id"], shelf_id)).fetchone() is None:
                raise QanunError("قفسهٔ انتخاب‌شده با شرایط نگهداری دارو سازگار نیست.")
            conn.execute("UPDATE batches SET shelf_id=? WHERE receipt_id=?", (shelf_id, receipt_id))
            audit(conn, actor, "batch_move", f"جابه‌جایی سری {batch['lot_number']}",
                  receipt_id=receipt_id)
