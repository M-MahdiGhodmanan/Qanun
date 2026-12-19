"""Optional demonstration data seeding."""

from __future__ import annotations

from database import seed_demo

from .base import ServiceBase
from .common import public_user


class DemoMixin(ServiceBase):
    """Seed a small, coherent demo dataset through normal business operations."""

    def seed_demo(self):
        """Seed initial demo data and a sample sale and waste request when the database is empty."""
        created = seed_demo(self.db)
        if not created:
            return False
        with self.db.read() as conn:
            pharmacist = conn.execute("SELECT * FROM users WHERE username='pharmacist'").fetchone()
            drugs = {row["drug_code"]: row["drug_id"] for row in conn.execute(
                "SELECT drug_id, drug_code FROM drugs")}
            batches = {row["lot_number"]: row["receipt_id"] for row in conn.execute(
                "SELECT receipt_id, lot_number FROM batches")}
        actor = public_user(pharmacist)
        self.sales_commit(actor, [
            {"drug_id": drugs["DRG-001"], "quantity": 10},
            {"drug_id": drugs["DRG-003"], "quantity": 2, "prescription_no": "RX-1001"},
        ], national_id="0012345678")
        self.waste_request(actor, batches["LOT-C"], 1, "بستهٔ آسیب‌دیده در قفسه")
        return True
