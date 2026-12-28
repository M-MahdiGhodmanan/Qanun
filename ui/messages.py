"""Internal notices and manager work reports."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPushButton, QTextEdit, QTabWidget,
    QVBoxLayout,
)

from .common import Page, fill_table, make_table, selected_row


class NoticeDialog(QDialog):
    """Compose, reply to, or report work on an internal notice."""
    def __init__(self, window, detail):
        super().__init__(window)
        self.window = window
        self.setWindowTitle("پیام داخلی")
        self.resize(640, 560)
        outer = QVBoxLayout(self)
        body = QLabel(detail["notice"]["body"])
        body.setWordWrap(True)
        body.setObjectName("subhead")
        outer.addWidget(body)
        meta = QLabel("گیرندگان: " + "، ".join(row["full_name"] for row in detail["recipients"]))
        meta.setObjectName("muted")
        meta.setWordWrap(True)
        outer.addWidget(meta)
        is_sender = window.user["user_id"] == detail["notice"]["sender_id"]
        outer.addWidget(QLabel("پاسخ‌ها" if is_sender else "پاسخ‌های من"))
        replies = make_table([("نویسنده", "author"), ("متن", "body"), ("زمان", "sent_at")])
        fill_table(replies, detail["replies"], [("", "author"), ("", "body"), ("", "sent_at")])
        outer.addWidget(replies, 1)
        outer.addWidget(QLabel("گزارش‌های کار" if is_sender else "گزارش‌های من"))
        reports = make_table([("نویسنده", "author"), ("متن", "body"),
                              ("زمان", "submitted_at")])
        fill_table(reports, detail["reports"],
                   [("", "author"), ("", "body"), ("", "submitted_at")])
        outer.addWidget(reports, 1)
        self.body = QTextEdit()
        self.body.setFixedHeight(70)
        self.body.setPlaceholderText("متن پاسخ یا گزارش کار")
        outer.addWidget(self.body)
        row = QHBoxLayout()
        row.addStretch(1)
        if window.user["user_id"] in {item["user_id"] for item in detail["recipients"]}:
            row.addWidget(self.button("ارسال پاسخ", self.reply))
            row.addWidget(self.button("ثبت گزارش کار", self.report))
        close = QPushButton("بستن")
        close.clicked.connect(self.accept)
        row.addWidget(close)
        outer.addLayout(row)
        self.notice_id = detail["notice"]["notice_id"]

    def button(self, text, slot):
        button = QPushButton(text)
        button.clicked.connect(lambda checked=False, target=slot: target())
        return button

    def reply(self):
        text = self.body.toPlainText().strip()
        if not text:
            return
        self.window.call(lambda: self.client.call("notices.reply", notice_id=self.notice_id,
                                                  body=text), lambda _result: self.accept())

    def report(self):
        text = self.body.toPlainText().strip()
        if not text:
            return
        self.window.call(lambda: self.client.call("work.reports.submit",
                                                  notice_id=self.notice_id, body=text),
                         lambda _result: self.accept())


class MessagesPage(Page):
    """Inbox of internal notices for the signed-in employee."""
    title = "پیام‌ها"

    def build(self):
        row = self.lane()
        row.addStretch(1)
        if self.role == "manager":
            row.addWidget(self.button("پیام جدید", self.compose, True))
        row.addWidget(self.button("باز کردن", self.open_selected))
        self.tabs = QTabWidget()
        self.inbox = make_table([("فرستنده", "sender_name"), ("متن", "body"),
                                 ("زمان", "sent_at"), ("پاسخ", "replied"), ("گزارش", "reported")])
        self.inbox.doubleClicked.connect(lambda _: self.open_selected())
        self.tabs.addTab(self.inbox, "صندوق ورودی")
        self.sent = None
        if self.role == "manager":
            self.sent = make_table([("متن", "body"), ("زمان", "sent_at"),
                                    ("گیرندگان", "recipients"), ("پاسخ", "replies"),
                                    ("گزارش", "reports")])
            self.tabs.addTab(self.sent, "ارسال‌شده")
        self.area.addWidget(self.tabs, 1)
        self.inbox_rows = []
        self.sent_rows = []
        self.staff = []

    def load(self):
        def work():
            data = {"inbox": self.client.call("notices.inbox")}
            if self.role == "manager":
                data["sent"] = self.client.call("notices.sent")
                data["staff"] = self.client.call("users.list")
            return data

        self.window.call(work, self.show_data)

    def show_data(self, data):
        self.inbox_rows = data["inbox"]
        fill_table(self.inbox, self.inbox_rows,
                   [("", "sender_name"), ("", "body"), ("", "sent_at"),
                    ("", "replied"), ("", "reported")])
        if self.sent is not None:
            self.sent_rows = data["sent"]
            self.staff = data["staff"]
            fill_table(self.sent, self.sent_rows,
                       [("", "body"), ("", "sent_at"), ("", "recipients"),
                        ("", "replies"), ("", "reports")])

    def open_selected(self):
        if self.tabs.currentIndex() == 0:
            record = selected_row(self.inbox, self.inbox_rows)
        else:
            record = selected_row(self.sent, self.sent_rows) if self.sent else None
        if not record:
            return
        self.window.call(lambda: self.client.call("notices.detail",
                                                  notice_id=record["notice_id"]),
                         lambda detail: (NoticeDialog(self.window, detail).exec(), self.load()))

    def compose(self):
        staff = self.staff or []
        values = self.window.ask("پیام داخلی جدید", [
            {"key": "user_ids", "label": "گیرندگان", "type": "checks",
             "options": [(row["full_name"], row["user_id"]) for row in staff
                             if row.get("is_active", 1) == 1]},
            {"key": "body", "label": "متن پیام", "type": "multiline"}])
        if values is None:
            return
        self.window.call(lambda: self.client.call("notices.send", **values), lambda _r: self.load())
