"""Drug catalog page and its alternatives and batch dialogs."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLineEdit,
    QMessageBox, QPushButton, QVBoxLayout,
)

from .common import (
    CATEGORY_NAMES, DIRECTION_NAMES, Page, fill_combo, fill_table,
    make_table, selected_row, tint_expiry,
)
from .tables import BATCH_COLUMNS, CATALOG_COLUMNS


class CatalogPage(Page):
    """Searchable drug catalog with manager-only maintenance actions."""
    title = "داروها"

    def build(self):
        row = self.lane()
        self.search = QLineEdit()
        self.search.setPlaceholderText("جستجوی نام، کد یا بارکد")
        row.addWidget(self.search, 1)
        self.show_inactive = QCheckBox("نمایش غیرفعال‌ها")
        self.show_inactive.toggled.connect(lambda _: self.load())
        row.addWidget(self.show_inactive)
        if self.role in ("pharmacist", "manager"):
            row.addWidget(self.button("داروی جدید", lambda: self.edit(None), True))
        row.addWidget(self.button("ویرایش", self.edit_selected))
        row.addWidget(self.button("سری‌ها", self.show_batches))
        if self.role == "manager":
            row.addWidget(self.button("قیمت", self.set_price))
        row.addWidget(self.button("جایگزین‌ها", self.alternatives))
        if self.role in ("pharmacist", "manager"):
            row.addWidget(self.button("غیرفعال‌سازی", self.deactivate))
            row.addWidget(self.button("فعال‌سازی", self.activate))
        self.table = make_table(CATALOG_COLUMNS)
        self.table.doubleClicked.connect(lambda _: self.edit(selected_row(self.table, self.rows)))
        self.area.addWidget(self.table, 1)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(350)
        self.timer.timeout.connect(self.load)
        self.search.textChanged.connect(lambda _: self.timer.start())
        self.profiles = []

    def load(self):
        query = self.search.text().strip()

        def work():
            return {"drugs": self.client.call(
                        "drugs.list", query=query,
                        include_inactive=self.show_inactive.isChecked()),
                    "profiles": self.client.call("profiles.list")}

        self.window.call(work, self.show_data)

    def show_data(self, data):
        self.profiles = data["profiles"]
        self.rows = data["drugs"]
        fill_table(self.table, self.rows, CATALOG_COLUMNS)

    def drug_fields(self):
        fields = [
            {"key": "drug_code", "label": "کد دارو", "type": "text"},
            {"key": "barcode", "label": "بارکد", "type": "text"},
            {"key": "brand_name", "label": "نام تجاری", "type": "text"},
            {"key": "generic_name", "label": "نام ژنریک", "type": "text"},
            {"key": "manufacturer", "label": "شرکت سازنده", "type": "text"},
            {"key": "dose", "label": "دوز", "type": "text"},
            {"key": "form", "label": "شکل دارویی", "type": "text"},
            {"key": "category", "label": "دسته", "type": "choice",
             "options": [(label, key) for key, label in CATEGORY_NAMES.items()]},
            {"key": "storage_profile_id", "label": "شرایط نگهداری", "type": "choice",
             "options": [(profile["conditions"], profile["profile_id"]) for profile in self.profiles]},
        ]
        if self.role == "manager":
            fields += [
                {"key": "official_price", "label": "قیمت مصوب (ریال)", "type": "money"},
                {"key": "min_stock", "label": "حداقل موجودی", "type": "int"},
                {"key": "max_purchase_qty", "label": "سقف خرید", "type": "int?"},
            ]
        fields.append({"key": "is_active", "label": "فعال", "type": "check", "default": True})
        return fields

    def edit(self, record):
        if self.role not in ("pharmacist", "manager"):
            QMessageBox.information(self, "دسترسی", "ویرایش دارو فقط برای داروساز و مدیر است.")
            return
        title = "ویرایش دارو" if record else "داروی جدید"
        values = self.window.ask(title, self.drug_fields(), record)
        if values is None:
            return
        if record:
            self.window.call(lambda: self.client.call("drugs.update", drug_id=record["drug_id"],
                                                      data=values), self.reload)
        else:
            self.window.call(lambda: self.client.call("drugs.create", data=values), self.reload)

    def edit_selected(self):
        record = selected_row(self.table, self.rows)
        if record:
            self.edit(record)

    def reload(self, _result=None):
        self.load()

    def set_price(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        values = self.window.ask(f"قیمت {record['brand_name']}",
                                 [{"key": "price", "label": "قیمت مصوب (ریال)", "type": "money",
                                   "default": record["official_price"]}])
        if values:
            self.window.call(lambda: self.client.call("drugs.set_price", drug_id=record["drug_id"],
                                                      price=values["price"]), self.reload)

    def deactivate(self):
        record = selected_row(self.table, self.rows)
        if not record or not record["active"]:
            return
        if QMessageBox.question(self, "غیرفعال‌سازی",
                                f"داروی {record['brand_name']} غیرفعال شود؟") != QMessageBox.Yes:
            return
        self.window.call(lambda: self.client.call("drugs.deactivate", drug_id=record["drug_id"]),
                         self.reload)

    def activate(self):
        record = selected_row(self.table, self.rows)
        if not record or record["active"]:
            return
        if QMessageBox.question(self, "فعال‌سازی",
                                f"داروی {record['brand_name']} دوباره فعال شود؟") != QMessageBox.Yes:
            return
        self.window.call(lambda: self.client.call(
            "drugs.update", drug_id=record["drug_id"], data={"is_active": True}), self.reload)

    def alternatives(self):
        record = selected_row(self.table, self.rows)
        if not record or self.role not in ("pharmacist", "manager"):
            return
        AlternativesDialog(self.window, record, self.rows).exec()

    def show_batches(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        self.window.call(lambda: self.client.call("drugs.detail", drug_id=record["drug_id"]),
                         lambda data: BatchDialog(self.window, record, data["batches"]).exec())


class AlternativesDialog(QDialog):
    """Dialog for viewing and editing bidirectional drug substitutions."""
    columns = [("داروی جایگزین", "other_name"),
               ("نوع", lambda row: DIRECTION_NAMES.get(row["direction"], row["direction"]))]

    def __init__(self, window, drug, drugs):
        super().__init__(window)
        self.window = window
        self.client = window.client
        self.drug = drug
        self.drugs = [item for item in drugs
                      if item["drug_id"] != drug["drug_id"] and item["active"]]
        self.rows = []
        self.setWindowTitle(f"جایگزین‌های {drug['brand_name']}")
        self.resize(560, 520)
        outer = QVBoxLayout(self)
        self.table = make_table(self.columns)
        outer.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.other = QComboBox()
        fill_combo(self.other, self.drugs, lambda item: item["brand_name"],
                   lambda item: item["drug_id"])
        self.direction = QComboBox()
        self.direction.addItem("یک‌طرفه", "oneWay")
        self.direction.addItem("دوطرفه", "twoWay")
        row.addWidget(self.other, 2)
        row.addWidget(self.direction, 1)
        row.addWidget(self.button("افزودن", self.add))
        row.addWidget(self.button("حذف انتخاب", self.remove))
        outer.addLayout(row)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.button(QDialogButtonBox.Close).setText("بستن")
        close.rejected.connect(self.reject)
        outer.addWidget(close)
        self.reload()

    def button(self, text, slot):
        button = QPushButton(text)
        button.clicked.connect(lambda checked=False, target=slot: target())
        return button

    def reload(self, _result=None):
        self.window.call(lambda: self.client.call("substitutions.list",
                                                  drug_id=self.drug["drug_id"]), self.show_rows)

    def show_rows(self, rows):
        self.rows = rows
        fill_table(self.table, rows, self.columns)

    def add(self):
        other = self.other.currentData()
        if other is None:
            return
        self.window.call(lambda: self.client.call(
            "substitutions.set", original_drug_id=self.drug["drug_id"],
            alternative_drug_id=other, direction=self.direction.currentData()), self.reload)

    def remove(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        self.window.call(lambda: self.client.call(
            "substitutions.remove", original_drug_id=self.drug["drug_id"],
            alternative_drug_id=record["other_id"]), self.reload)


class BatchDialog(QDialog):
    """Read-only batch and expiry breakdown for a single drug."""
    def __init__(self, window, drug, batches):
        super().__init__(window)
        self.setWindowTitle(f"سری‌های {drug['brand_name']}")
        self.resize(720, 460)
        outer = QVBoxLayout(self)
        table = make_table(BATCH_COLUMNS)
        fill_table(table, batches, BATCH_COLUMNS)
        tint_expiry(table, batches, 1)
        outer.addWidget(table, 1)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.button(QDialogButtonBox.Close).setText("بستن")
        close.rejected.connect(self.reject)
        outer.addWidget(close)
