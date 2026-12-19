"""Operational reports, expiry alerts, and dashboard-style summaries."""

from __future__ import annotations

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import QDateEdit, QLabel, QSpinBox, QTabWidget

from .common import (
    CONDITION_NAMES, OUTCOME_NAMES, Page, WASTE_NAMES, fa, fill_table,
    make_table, money, tint_expiry,
)


class ReportsPage(Page):
    """Read-only operational reports with date and threshold filters."""
    title = "گزارش‌ها"
    specs = [
        ("stock", "reports.stock", "موجودی", {"warehouseKeeper"},
         [("دارو", "brand_name"), ("سری", "lot_number"), ("قفسه", "shelf_name"),
          ("انقضا", "expiry_date"), ("موجودی", "physical_qty"),
          ("خرید", lambda row: money(row["purchase_price"]))], False),
        ("expiring", "reports.expiring", "نزدیک انقضا", {"warehouseKeeper"},
         [("دارو", "brand_name"), ("سری", "lot_number"), ("قفسه", "shelf_name"),
          ("انقضا", "expiry_date"), ("موجودی", "physical_qty"),
          ("روز مانده", lambda row: fa(row["days_left"]))], False),
        ("intake", "reports.intake", "ورود کالا", {"warehouseKeeper"},
         [("تاریخ", "received_at"), ("دارو", "brand_name"), ("سری", "lot_number"),
          ("تعداد", lambda row: fa(row["received_qty"])),
          ("قیمت خرید", lambda row: money(row["purchase_price"])),
          ("تأمین‌کننده", "supplier_name"), ("ثبت‌کننده", "receiver")], True),
        ("sales", "reports.sales", "فروش", {"pharmacist"},
         [("فاکتور", "invoice_no"), ("تاریخ", "issued_at"), ("دارو", "brand_name"),
          ("تعداد", lambda row: fa(row["quantity"])),
          ("قیمت", lambda row: money(row["unit_sale_price"])),
          ("جمع", lambda row: money(row["subtotal"])), ("داروساز", "issuer")], True),
        ("returns", "reports.returns", "مرجوعی", {"pharmacist"},
         [("تاریخ", "recorded_at"), ("دارو", "brand_name"), ("سری", "lot_number"),
          ("تعداد", lambda row: fa(row["quantity"])),
          ("وضعیت", lambda row: CONDITION_NAMES.get(row["item_condition"], row["item_condition"])),
          ("نتیجه", lambda row: OUTCOME_NAMES.get(row["outcome"], row["outcome"])),
          ("دلیل", "reason"), ("ثبت‌کننده", "recorder")], True),
        ("waste", "reports.waste", "ضایعات", {"pharmacist"},
         [("تاریخ", "recorded_at"), ("دارو", "brand_name"), ("سری", "lot_number"),
          ("تعداد", lambda row: fa(row["quantity"])), ("دلیل", "reason"),
          ("وضعیت", lambda row: WASTE_NAMES.get(row["status"], row["status"])),
          ("درخواست‌کننده", "submitter"),
          ("تأییدکننده", lambda row: row["finalizer"] or "—")], True),
    ]

    def build(self):
        filters = self.lane()
        filters.addWidget(QLabel("از"))
        self.start = QDateEdit()
        self.start.setCalendarPopup(True)
        self.start.setDisplayFormat("yyyy-MM-dd")
        self.start.setLayoutDirection(Qt.LeftToRight)
        self.start.setDate(QDate.currentDate().addDays(-30))
        filters.addWidget(self.start)
        filters.addWidget(QLabel("تا"))
        self.end = QDateEdit()
        self.end.setCalendarPopup(True)
        self.end.setDisplayFormat("yyyy-MM-dd")
        self.end.setLayoutDirection(Qt.LeftToRight)
        self.end.setDate(QDate.currentDate())
        filters.addWidget(self.end)
        filters.addWidget(QLabel("بازهٔ انقضا (روز)"))
        self.days = QSpinBox()
        self.days.setRange(1, 365)
        self.days.setValue(60)
        filters.addWidget(self.days)
        filters.addWidget(self.button("اعمال", lambda: self.load(), True))
        filters.addStretch(1)
        self.tabs = QTabWidget()
        self.area.addWidget(self.tabs, 1)
        self.tables = {}
        for key, _cmd, label, roles, columns, dated in self.specs:
            if self.role != "manager" and self.role not in roles:
                continue
            table = make_table(columns)
            self.tables[key] = (table, columns)
            self.tabs.addTab(table, label)

    def load(self):
        date_from = self.start.date().toString("yyyy-MM-dd")
        date_to = self.end.date().toString("yyyy-MM-dd")
        calls = []
        for key, cmd, _label, roles, _columns, dated in self.specs:
            if key not in self.tables:
                continue
            params = {}
            if dated:
                params = {"date_from": date_from, "date_to": date_to}
            elif key == "expiring":
                params = {"days": self.days.value()}
            calls.append((key, cmd, params))

        def work():
            return {key: self.client.call(cmd, **params) for key, cmd, params in calls}

        self.window.call(work, self.show_data)

    def show_data(self, data):
        for key, rows in data.items():
            table, columns = self.tables[key]
            fill_table(table, rows, columns)
            if key == "expiring":
                tint_expiry(table, rows, 3)
