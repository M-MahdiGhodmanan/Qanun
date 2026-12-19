"""Column definitions shared by read-only UI tables and printable views."""

from __future__ import annotations

from .common import CATEGORY_NAMES, WASTE_NAMES, fa, money


CATALOG_COLUMNS = [("کد", "drug_code"), ("نام", "brand_name"), ("ژنریک", "generic_name"),
                   ("دسته", lambda row: CATEGORY_NAMES.get(row["category"], row["category"])),
                   ("قیمت", lambda row: money(row["official_price"])),
                   ("موجودی", "stock"), ("حداقل", "min_stock"),
                   ("سقف", lambda row: fa(row["max_purchase_qty"]) if row["max_purchase_qty"] else "—"),
                   ("وضعیت", lambda row: "فعال" if row["active"] else "غیرفعال")]


BATCH_COLUMNS = [("سری", "lot_number"), ("انقضا", "expiry_date"),
                 ("روز مانده", lambda row: fa(row["days_left"])),
                 ("موجودی", "physical_qty"), ("قفسه", "shelf_name"),
                 ("وضعیت", lambda row: "قابل فروش" if row["sellable"] else "غیرقابل فروش"),
                 ("خرید", lambda row: money(row["purchase_price"]))]


SALE_COLUMNS = [("دارو", "drug_name"), ("تعداد", lambda row: fa(row["quantity"])),
                ("نسخه", "prescription_no"), ("سری", "lot_number"),
                ("قیمت واحد", lambda row: money(row["unit_price"])),
                ("جمع", lambda row: money(row["quantity"] * row["unit_price"]))]


INVOICE_COLUMNS = [("شماره", "invoice_no"), ("تاریخ", "issued_at"), ("صادرکننده", "issuer"),
                   ("کد ملی بیمار", lambda row: row["patient_national_id"] or "—"),
                   ("مبلغ", lambda row: money(row["total"]))]


WASTE_COLUMNS = [("دارو", "brand_name"), ("سری", "lot_number"),
                 ("تعداد", lambda row: fa(row["quantity"])), ("دلیل", "reason"),
                 ("وضعیت", lambda row: WASTE_NAMES.get(row["status"], row["status"])),
                 ("درخواست‌کننده", "submitted_name"),
                 ("تأییدکننده", lambda row: row["finalized_name"] or "—"),
                 ("تاریخ", "recorded_at")]
