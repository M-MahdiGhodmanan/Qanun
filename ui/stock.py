"""Warehouse locations, stock intake, and FEFO-facing stock views."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QTabWidget,
    QVBoxLayout, QWidget,
)

from .common import (
    LOCATION_KIND_NAMES, Page, fill_combo, fill_table, make_table,
    selected_row, tint_expiry,
)
from .tables import BATCH_COLUMNS


class StockPage(Page):
    """Warehouse operations: locations, receipts, shelf moves, exits, and waste requests."""
    title = "انبار و قفسه‌ها"

    def build(self):
        self.drugs = []
        self.batches = []
        self.shelves = []
        self.profiles = []
        self.locations = []
        self.tabs = QTabWidget()
        self.area.addWidget(self.tabs, 1)
        batch_tab = QWidget()
        batch_box = QVBoxLayout(batch_tab)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("جستجو یا اسکن بارکد")
        self.search.textChanged.connect(lambda _: self.filter_drugs())
        row.addWidget(self.search, 2)
        self.drug_combo = QComboBox()
        self.drug_combo.setMinimumWidth(260)
        self.drug_combo.currentIndexChanged.connect(lambda _: self.load_batches())
        row.addWidget(QLabel("دارو"))
        row.addWidget(self.drug_combo, 1)
        if self.role in ("warehouseKeeper", "manager"):
            row.addWidget(self.button("ورود کالا", self.receive, True))
            row.addWidget(self.button("جابه‌جایی", self.move))
            row.addWidget(self.button("خروج غیرفروش", self.exit))
        if self.role == "pharmacist":
            row.addWidget(self.button("درخواست ضایعات", self.request_waste))
        if self.role == "manager":
            row.addWidget(self.button("ضایعات مستقیم", self.direct_waste))
        batch_box.addLayout(row)
        self.batch_table = make_table(BATCH_COLUMNS)
        batch_box.addWidget(self.batch_table, 1)
        self.tabs.addTab(batch_tab, "سری‌ها")
        location_tab = QWidget()
        location_box = QVBoxLayout(location_tab)
        location_row = QHBoxLayout()
        location_row.addStretch(1)
        if self.role in ("warehouseKeeper", "manager"):
            location_row.addWidget(self.button("محل جدید", self.create_location, True))
        location_box.addLayout(location_row)
        self.location_table = make_table([("نام", "name"), ("نوع", "kind"),
                                          ("موجودی", "units"), ("شرایط", "profile_ids")])
        location_box.addWidget(self.location_table, 1)
        self.tabs.addTab(location_tab, "قفسه‌ها")

    def load(self):
        def work():
            return {"drugs": self.client.call("drugs.list"),
                    "locations": self.client.call("locations.list"),
                    "profiles": self.client.call("profiles.list")}

        self.window.call(work, self.show_data)

    def show_data(self, data):
        self.drugs = data["drugs"]
        self.locations = data["locations"]
        self.profiles = data["profiles"]
        self.filter_drugs()
        fill_table(self.location_table, self.locations,
                   [("نام", "name"),
                    ("نوع", lambda row: LOCATION_KIND_NAMES.get(row["kind"], row["kind"])),
                    ("موجودی", "units"), ("شرایط", "profile_ids")])

    def filter_drugs(self):
        query = self.search.text().strip()
        rows = [row for row in self.drugs
                if not query or query in row["brand_name"] or query in row["generic_name"]
                or query in row["drug_code"] or query in row["barcode"]]
        current = self.drug_combo.currentData()
        fill_combo(self.drug_combo, rows,
                   lambda item: f"{item['brand_name']} ({item['drug_code']})",
                   lambda item: item["drug_id"])
        index = self.drug_combo.findData(current)
        self.drug_combo.setCurrentIndex(index if index >= 0 else 0)
        self.load_batches()

    def load_batches(self):
        drug_id = self.drug_combo.currentData()
        if drug_id is None:
            self.batches = []
            fill_table(self.batch_table, [], BATCH_COLUMNS)
            return

        def work():
            return {"batches": self.client.call("stock.batches", drug_id=drug_id),
                    "shelves": self.client.call("locations.suggest", drug_id=drug_id)}

        def done(data):
            self.batches = data["batches"]
            self.shelves = data["shelves"]
            fill_table(self.batch_table, self.batches, BATCH_COLUMNS)
            tint_expiry(self.batch_table, self.batches, 1)

        self.window.call(work, done)

    def batch(self):
        record = selected_row(self.batch_table, self.batches)
        if not record:
            QMessageBox.information(self, "انتخاب", "ابتدا یک سری را انتخاب کنید.")
        return record

    def shelf_options(self):
        return [(f"{shelf['name']} (خالی)" if shelf.get("is_empty") else shelf["name"],
                 shelf["location_id"]) for shelf in self.shelves]

    def receive(self):
        drug = self.drug_combo.currentData()
        if drug is None:
            return
        if not self.shelves:
            QMessageBox.warning(self, "قفسه", "برای این دارو قفسهٔ سازگار تعریف نشده است.")
            return
        values = self.window.ask("ورود کالا", [
            {"key": "lot_number", "label": "شماره سری", "type": "text"},
            {"key": "expiry_date", "label": "تاریخ انقضا", "type": "date"},
            {"key": "quantity", "label": "تعداد", "type": "int"},
            {"key": "purchase_price", "label": "قیمت خرید (ریال)", "type": "money"},
            {"key": "supplier", "label": "تأمین‌کننده", "type": "text"},
            {"key": "shelf_id", "label": "قفسه", "type": "choice", "options": self.shelf_options()},
        ])
        if values is None:
            return
        self.window.call(lambda: self.client.call("stock.receive", drug_id=drug, **values),
                         self.received)

    def received(self, result):
        if result.get("warning"):
            QMessageBox.information(self, "هشدار", result["warning"])
        self.load_batches()

    def move(self):
        record = self.batch()
        if not record:
            return
        options = self.shelf_options()
        if not options:
            return
        values = self.window.ask("جابه‌جایی سری", [
            {"key": "shelf_id", "label": "قفسهٔ مقصد", "type": "choice", "options": options,
             "default": record["shelf_id"]}])
        if values:
            self.window.call(lambda: self.client.call(
                "locations.move_batch", receipt_id=record["receipt_id"],
                shelf_id=values["shelf_id"]), self.after_write)

    def exit(self):
        drug = self.drug_combo.currentData()
        if drug is None:
            return
        options = [("خودکار (نزدیک‌ترین انقضا)", None)]
        options += [(f"{batch['lot_number']} — {batch['shelf_name']} — {batch['expiry_date']}",
                     batch["receipt_id"]) for batch in self.batches if batch["sellable"]]
        values = self.window.ask("خروج غیرفروش", [
            {"key": "quantity", "label": "تعداد", "type": "int", "default": 1},
            {"key": "exit_type", "label": "نوع خروج", "type": "text", "default": "مصرف داخلی"},
            {"key": "reason", "label": "دلیل", "type": "text"},
            {"key": "receipt_id", "label": "سری", "type": "choice", "options": options},
        ])
        if values:
            self.window.call(lambda: self.client.call(
                "stock.exit", drug_id=drug, **values), self.after_write)

    def request_waste(self):
        record = self.batch()
        if not record:
            return
        values = self.window.ask("درخواست ضایعات", [
            {"key": "quantity", "label": "تعداد", "type": "int", "default": 1},
            {"key": "reason", "label": "دلیل", "type": "text"}])
        if values:
            self.window.call(lambda: self.client.call(
                "waste.request", receipt_id=record["receipt_id"], **values), self.after_write)

    def direct_waste(self):
        record = self.batch()
        if not record:
            return
        values = self.window.ask("ثبت ضایعات مستقیم", [
            {"key": "quantity", "label": "تعداد", "type": "int", "default": 1},
            {"key": "reason", "label": "دلیل", "type": "text"}])
        if values:
            self.window.call(lambda: self.client.call(
                "waste.create", receipt_id=record["receipt_id"], **values), self.after_write)

    def create_location(self):
        values = self.window.ask("محل جدید", [
            {"key": "kind", "label": "نوع محل", "type": "choice",
             "options": [(LOCATION_KIND_NAMES[key], key) for key in ("shelf", "section", "warehouse")]},
            {"key": "name", "label": "نام محل", "type": "text"},
            {"key": "description", "label": "توضیح", "type": "text"},
            {"key": "profile_ids", "label": "شرایط مجاز", "type": "checks",
             "options": [(profile["conditions"], profile["profile_id"])
                         for profile in self.profiles]}])
        if values is None:
            return
        self.window.call(lambda: self.client.call("locations.create", **values), self.after_write)

    def after_write(self, _result=None):
        self.load()
