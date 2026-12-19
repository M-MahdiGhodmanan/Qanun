"""Sales, invoices, returns, and waste pages for pharmacy staff."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QSpinBox, QVBoxLayout,
)

from ui_theme import COLORS

from .common import (
    OUTCOME_NAMES, Page, WASTE_NAMES, fa, fill_combo, fill_table,
    make_table, money, print_invoice, selected_row,
)
from .tables import INVOICE_COLUMNS, SALE_COLUMNS, WASTE_COLUMNS


class SalePage(Page):
    """Quote builder that submits an atomic FEFO sale and optional patient national ID."""
    title = "فروش و صدور فاکتور"
    auto_refresh = True

    def build(self):
        self.drugs = []
        self.by_id = {}
        self.basket = []
        self.quote_lines = None
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("جستجوی نام، کد یا بارکد")
        self.drug = QComboBox()
        self.drug.setMinimumWidth(240)
        self.qty = QSpinBox()
        self.qty.setRange(1, 999)
        self.batch = QComboBox()
        self.batch.setMinimumWidth(210)
        self.rx = QLineEdit()
        self.rx.setPlaceholderText("شماره نسخه")
        self.rx.setFixedWidth(150)
        row.addWidget(self.search, 2)
        row.addWidget(self.drug, 3)
        row.addWidget(QLabel("تعداد"))
        row.addWidget(self.qty)
        row.addWidget(self.batch, 2)
        row.addWidget(self.rx, 1)
        row.addWidget(self.button("افزودن", self.add_item, True))
        self.area.addLayout(row)
        self.batch_note = QLabel()
        self.batch_note.setObjectName("muted")
        self.area.addWidget(self.batch_note)
        self.table = make_table(SALE_COLUMNS)
        self.area.addWidget(self.table, 1)
        footer = QHBoxLayout()
        self.patient = QLineEdit()
        self.patient.setPlaceholderText("کد ملی بیمار (اختیاری)")
        footer.addWidget(self.patient, 2)
        footer.addWidget(self.button("حذف قلم", self.remove_item))
        footer.addWidget(self.button("خالی کردن سبد", self.clear_basket))
        footer.addStretch(1)
        self.total = QLabel("جمع: ۰ ریال")
        self.total.setObjectName("total")
        footer.addWidget(self.total)
        footer.addWidget(self.button("ثبت فروش", self.commit, True))
        self.area.addLayout(footer)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet(f"color: {COLORS['red']};")
        self.area.addWidget(self.note)
        self.search.textChanged.connect(lambda _: self.filter_drugs())
        self.drug.currentIndexChanged.connect(lambda _: self.load_batches())

    def load(self):
        def work():
            return self.client.call("drugs.list")

        def done(rows):
            self.drugs = [row for row in rows if row["active"] and row["price_set"]]
            self.by_id = {row["drug_id"]: row for row in self.drugs}
            self.filter_drugs()
            self.show_basket()

        self.window.call(work, done)

    def filter_drugs(self):
        query = self.search.text().strip()
        rows = [row for row in self.drugs if not query or query in row["brand_name"]
                or query in row["generic_name"] or query in row["drug_code"]
                or query in row["barcode"]]
        current = self.drug.currentData()
        fill_combo(self.drug, rows, lambda row: row["brand_name"], lambda row: row["drug_id"])
        index = self.drug.findData(current)
        self.drug.setCurrentIndex(index if index >= 0 else 0)
        self.load_batches()

    def load_batches(self):
        drug_id = self.drug.currentData()
        self.batch.clear()
        self.batch.addItem("خودکار (نزدیک‌ترین انقضا)", None)
        self.batch_note.setText("")
        if drug_id is None:
            return

        def done(data):
            if self.drug.currentData() != drug_id:
                return
            for item in data["batches"]:
                if item["sellable"]:
                    self.batch.addItem(
                        f"{item['lot_number']} — {item['shelf_name']} — "
                        f"{money(item['physical_qty'])} عدد — {item['expiry_date']}",
                        item["receipt_id"])
            alternatives = data["alternatives"]
            if alternatives:
                names = "، ".join(f"{item['brand_name']} ({fa(item['stock'])} عدد)"
                                  for item in alternatives)
                self.batch_note.setText(f"جایگزین‌های ثبت‌شده: {names}")

        self.window.call(lambda: self.client.call("drugs.detail", drug_id=drug_id), done)

    def add_item(self):
        drug_id = self.drug.currentData()
        if drug_id is None:
            return
        drug = self.by_id[drug_id]
        prescription = self.rx.text().strip() or None
        if drug["category"] != "OTC" and not prescription:
            QMessageBox.information(self, "نسخه", "برای داروی نسخه‌ای شماره نسخه لازم است.")
            return
        receipt = self.batch.currentData()
        lot = "FEFO"
        if receipt is not None:
            lot = self.batch.currentText().split(" — ")[0]
        for item in self.basket:
            if (item["drug_id"], item["receipt_id"], item["prescription_no"]) == (drug_id, receipt, prescription):
                item["quantity"] += self.qty.value()
                break
        else:
            self.basket.append({"drug_id": drug_id, "drug_name": drug["brand_name"],
                                "quantity": self.qty.value(), "receipt_id": receipt,
                                "lot_number": lot, "prescription_no": prescription,
                                "unit_price": drug["official_price"]})
        self.rx.clear()
        self.show_basket()

    def remove_item(self):
        index = self.table.currentRow()
        if 0 <= index < len(self.basket):
            self.basket.pop(index)
        self.show_basket()

    def clear_basket(self):
        self.basket = []
        self.patient.clear()
        self.show_basket()

    def items(self):
        return [{"drug_id": item["drug_id"], "quantity": item["quantity"],
                 "prescription_no": item["prescription_no"], "receipt_id": item["receipt_id"]}
                for item in self.basket]

    def show_basket(self):
        fill_table(self.table, self.basket, SALE_COLUMNS)
        total = sum(item["quantity"] * item["unit_price"] for item in self.basket)
        self.total.setText(f"جمع: {money(total)} ریال")
        if not self.basket:
            return

        def done(result):
            if result["ok"]:
                self.note.setText("")
            else:
                alternatives = result.get("alternatives") or []
                text = result["message"]
                if alternatives:
                    text += " | جایگزین: " + "، ".join(item["brand_name"] for item in alternatives)
                self.note.setText(text)

        def failed(message):
            self.note.setText(message)

        self.window.call(lambda: self.client.call("sales.quote", items=self.items()), done, failed)

    def commit(self):
        if not self.basket:
            return
        items = self.items()
        national = self.patient.text().strip() or None

        def done(invoice):
            self.basket = []
            self.patient.clear()
            self.show_basket()
            self.window.call(lambda: self.client.call("sales.detail",
                                                      invoice_no=invoice["invoice_no"]),
                             lambda detail: InvoiceDialog(self.window, detail, True).exec())

        def failed(message):
            self.note.setText(message)

        # The server performs the stock check and FEFO allocation inside one
        # transaction; the client only submits the chosen basket and patient ID.
        self.window.call(lambda: self.client.call("sales.commit", items=items,
                                                  national_id=national), done, failed)


class InvoicesPage(Page):
    """Invoice list; patients only receive invoices matching their own national ID."""
    title = "فاکتورها"

    def build(self):
        row = self.lane()
        row.addWidget(QLabel("برای مشاهدهٔ اقلام، فاکتور را انتخاب و باز کنید."))
        row.addStretch(1)
        row.addWidget(self.button("باز کردن", self.open_selected, True))
        self.table = make_table(INVOICE_COLUMNS)
        self.table.doubleClicked.connect(lambda _: self.open_selected())
        self.area.addWidget(self.table, 1)

    def load(self):
        self.window.call(lambda: self.client.call("sales.invoices"), self.show_data)

    def show_data(self, rows):
        self.rows = rows
        fill_table(self.table, rows, INVOICE_COLUMNS)

    def open_selected(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        can_return = self.role in ("pharmacist", "manager")
        self.window.call(lambda: self.client.call("sales.detail",
                                                  invoice_no=record["invoice_no"]),
                         lambda detail: InvoiceDialog(self.window, detail, can_return,
                                                      self.role).exec())


class InvoiceDialog(QDialog):
    """Invoice details with print and return actions."""
    columns = [("دارو", "brand_name"), ("تعداد", lambda row: fa(row["quantity"])),
               ("قیمت واحد", lambda row: money(row["unit_sale_price"])),
               ("جمع", lambda row: money(row["quantity"] * row["unit_sale_price"])),
               ("سری", "lot_number"), ("انقضا", "expiry_date"),
               ("قفسه", "shelf_name"),
               ("نسخه", lambda row: row["prescription_no"] or "—"),
               ("انتخاب", lambda row: "دستی" if row["selection_mode"] == "manual" else "خودکار"),
               ("قابل مرجوعی", lambda row: fa(row["returnable"]))]
    patient_columns = columns[:4]

    def __init__(self, window, detail, can_return, role=None):
        super().__init__(window)
        self.window = window
        self.detail = detail
        self.lines = detail["lines"]
        # Patients see only the medication and quantity columns. The server
        # also omits stock/batch/return fields for patient-scoped responses.
        if role == "patient":
            self.columns = self.patient_columns
        self.setWindowTitle(f"فاکتور {detail['header']['invoice_no']}")
        self.resize(980, 620)
        outer = QVBoxLayout(self)
        header = detail["header"]
        title = QLabel(f"فاکتور {header['invoice_no']}")
        title.setObjectName("subhead")
        outer.addWidget(title)
        info = QLabel(f"{header['issued_at']} — صادرکننده: {header['issuer']} — "
                      f"بیمار: {header['patient_national_id'] or '—'} — "
                      f"جمع: {money(detail['total'])} ریال")
        info.setObjectName("muted")
        outer.addWidget(info)
        self.table = make_table(self.columns)
        fill_table(self.table, self.lines, self.columns)
        if self.lines:
            self.table.selectRow(0)
        outer.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.button("چاپ", lambda: print_invoice(self, self.detail)))
        close = QPushButton("بستن")
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        outer.addLayout(buttons)
        if can_return and any(line["returnable"] for line in self.lines):
            frame = QFrame()
            frame.setObjectName("card")
            frame.setAttribute(Qt.WA_StyledBackground, True)
            box = QHBoxLayout(frame)
            self.return_qty = QSpinBox()
            self.return_qty.setRange(1, 1)
            self.condition = QComboBox()
            self.condition.addItem("سالم", "sound")
            self.condition.addItem("آسیب‌دیده", "damaged")
            self.reason = QLineEdit()
            self.reason.setPlaceholderText("دلیل مرجوعی")
            box.addWidget(QLabel("مرجوعی قلم انتخابی:"))
            box.addWidget(QLabel("تعداد"))
            box.addWidget(self.return_qty)
            box.addWidget(self.condition)
            box.addWidget(self.reason, 1)
            box.addWidget(self.button("ثبت مرجوعی", self.create_return, True))
            outer.addWidget(frame)
            self.table.itemSelectionChanged.connect(self.line_changed)
            self.line_changed()

    def button(self, text, slot, primary=False):
        button = QPushButton(text)
        if primary:
            button.setObjectName("primary")
        button.clicked.connect(lambda checked=False, target=slot: target())
        return button

    def line_changed(self):
        record = selected_row(self.table, self.lines)
        self.return_qty.setMaximum(max(1, record["returnable"] if record else 1))
        self.return_qty.setEnabled(bool(record and record["returnable"]))

    def create_return(self):
        record = selected_row(self.table, self.lines)
        if not record:
            return
        payload = {"line_id": record["line_id"], "quantity": self.return_qty.value(),
                   "item_condition": self.condition.currentData(),
                   "reason": self.reason.text().strip()}

        def done(result):
            label = OUTCOME_NAMES.get(result["outcome"], result["outcome"])
            QMessageBox.information(self, "مرجوعی", f"مرجوعی ثبت شد: {label}")
            self.accept()

        self.window.call(lambda: self.client.call("returns.create", **payload), done)


class WastePage(Page):
    """Waste queue and manager-only finalization or direct waste entry."""
    title = "ضایعات"

    def build(self):
        row = self.lane()
        row.addStretch(1)
        if self.role == "manager":
            row.addWidget(self.button("تأیید ضایعات", self.finalize, True))
        row.addWidget(self.button("به‌روزرسانی", lambda: self.load()))
        self.table = make_table(WASTE_COLUMNS)
        self.area.addWidget(self.table, 1)

    def load(self):
        self.window.call(lambda: self.client.call("waste.list"), self.show_data)

    def show_data(self, rows):
        self.rows = rows
        fill_table(self.table, rows, WASTE_COLUMNS)

    def finalize(self):
        record = selected_row(self.table, self.rows)
        if not record:
            return
        if record["status"] != "pending":
            QMessageBox.information(self, "ضایعات", "این درخواست قبلاً تأیید شده است.")
            return
        if QMessageBox.question(self, "تأیید", f"ضایعات {record['brand_name']} تأیید شود؟") != QMessageBox.Yes:
            return
        self.window.call(lambda: self.client.call("waste.finalize", waste_id=record["waste_id"]),
                         lambda _result: self.load())
