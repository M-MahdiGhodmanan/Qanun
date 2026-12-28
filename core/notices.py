"""Internal notices, replies, and work reports."""

from __future__ import annotations

from database import now_text

from .base import ServiceBase
from .common import PermissionDenied, QanunError, audit, text, whole


class NoticesMixin(ServiceBase):
    """Manager-to-staff notices with recipient-scoped replies and work reports."""

    def notices_send(self, actor, user_ids, body):
        """Send an internal notice to one or more staff recipients; manager-only."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("ارسال اعلان فقط در اختیار مدیر است.")
        body = text(body, "متن اعلان")
        if not isinstance(user_ids, list) or not user_ids:
            raise QanunError("حداقل یک گیرنده انتخاب کنید.")
        with self.db.transaction() as conn:
            cursor = conn.execute(
                "INSERT INTO notifications(sender_id,body,sent_at) VALUES (?,?,?)",
                (actor["user_id"], body, now_text()))
            notice_id = cursor.lastrowid
            for user_id in user_ids:
                user_id = whole(user_id, "گیرنده", 1)
                row = conn.execute("SELECT role, is_active FROM users WHERE user_id=?", (user_id,)).fetchone()
                if row is None or row["role"] == "patient":
                    raise QanunError("گیرنده باید یکی از کارکنان باشد.")
                if row["role"] != "manager" and row["is_active"] != 1:
                    raise QanunError("گیرندهٔ غیرفعال نمی‌تواند اعلان دریافت کند.")
                conn.execute("INSERT INTO notification_recipients(notice_id,user_id) VALUES (?,?)",
                             (notice_id, user_id))
            audit(conn, actor, "notice_send", "ارسال اعلان داخلی")
            return notice_id

    def notices_inbox(self, actor):
        """List notices received by the authenticated staff member."""
        self._require(actor)
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT n.notice_id, n.body, n.sent_at, u.full_name AS sender_name,
                   EXISTS(SELECT 1 FROM notification_replies r
                          WHERE r.notice_id=n.notice_id AND r.author_id=?) AS replied,
                   EXISTS(SELECT 1 FROM work_reports w
                          WHERE w.notice_id=n.notice_id AND w.author_id=?) AS reported
                   FROM notifications n JOIN notification_recipients m ON m.notice_id=n.notice_id
                   JOIN users u ON u.user_id=n.sender_id
                   WHERE m.user_id=? ORDER BY n.sent_at DESC, n.notice_id DESC""",
                (actor["user_id"], actor["user_id"], actor["user_id"]))
            return [dict(row) for row in rows]

    def notices_sent(self, actor):
        """List notices sent by the manager with reply and report counts."""
        self._require(actor, allow_manager=False)
        if actor["role"] != "manager":
            raise PermissionDenied("این فهرست فقط برای مدیر است.")
        with self.db.read() as conn:
            rows = conn.execute(
                """SELECT n.notice_id, n.body, n.sent_at,
                   (SELECT group_concat(u.full_name, '، ') FROM notification_recipients m
                    JOIN users u ON u.user_id=m.user_id WHERE m.notice_id=n.notice_id) AS recipients,
                   (SELECT COUNT(*) FROM notification_replies r WHERE r.notice_id=n.notice_id) AS replies,
                   (SELECT COUNT(*) FROM work_reports w WHERE w.notice_id=n.notice_id) AS reports
                   FROM notifications n WHERE n.sender_id=? ORDER BY n.sent_at DESC, n.notice_id DESC""",
                (actor["user_id"],))
            return [dict(row) for row in rows]

    def notices_detail(self, actor, notice_id):
        """Return a notice and its visible thread to its sender or recipients.

        FR-22 addresses every reply and work report to the manager who sent the
        notice. The sender therefore receives the complete thread, while a
        recipient can read only their own submissions and never another
        recipient's report.
        """
        self._require(actor)
        notice_id = whole(notice_id, "شناسه اعلان", 1)
        with self.db.read() as conn:
            notice = conn.execute("SELECT * FROM notifications WHERE notice_id=?",
                                  (notice_id,)).fetchone()
            if notice is None:
                raise QanunError("اعلان پیدا نشد.")
            recipient = conn.execute(
                "SELECT 1 FROM notification_recipients WHERE notice_id=? AND user_id=?",
                (notice_id, actor["user_id"])).fetchone()
            is_sender = notice["sender_id"] == actor["user_id"]
            if not is_sender and recipient is None:
                raise PermissionDenied("این اعلان برای شما نیست.")

            reply_sql = """SELECT r.body, r.sent_at, u.full_name AS author
                           FROM notification_replies r
                           JOIN users u ON u.user_id=r.author_id
                           WHERE r.notice_id=?"""
            reply_params = [notice_id]
            if not is_sender:
                reply_sql += " AND r.author_id=?"
                reply_params.append(actor["user_id"])
            reply_sql += " ORDER BY r.sent_at, r.reply_id"
            replies = [dict(row) for row in conn.execute(reply_sql, reply_params)]

            report_sql = """SELECT w.body, w.submitted_at, u.full_name AS author
                            FROM work_reports w
                            JOIN users u ON u.user_id=w.author_id
                            WHERE w.notice_id=?"""
            report_params = [notice_id]
            if not is_sender:
                report_sql += " AND w.author_id=?"
                report_params.append(actor["user_id"])
            report_sql += " ORDER BY w.submitted_at, w.report_id"
            reports = [dict(row) for row in conn.execute(report_sql, report_params)]

            recipients = [dict(row) for row in conn.execute(
                """SELECT u.user_id, u.full_name FROM notification_recipients m
                   JOIN users u ON u.user_id=m.user_id WHERE m.notice_id=?""", (notice_id,))]
        return {"notice": dict(notice), "replies": replies, "reports": reports,
                "recipients": recipients}

    def notices_reply(self, actor, notice_id, body):
        """Append a recipient reply to a notice."""
        self._require(actor)
        body = text(body, "متن پاسخ")
        with self.db.transaction() as conn:
            notice_id = whole(notice_id, "شناسه اعلان", 1)
            if conn.execute("SELECT 1 FROM notification_recipients WHERE notice_id=? AND user_id=?",
                            (notice_id, actor["user_id"])).fetchone() is None:
                raise PermissionDenied("شما گیرندهٔ این اعلان نیستید.")
            conn.execute(
                "INSERT INTO notification_replies(notice_id,author_id,body,sent_at) VALUES (?,?,?,?)",
                (notice_id, actor["user_id"], body, now_text()))
            audit(conn, actor, "notice_reply", "پاسخ به اعلان مدیر")

    def work_reports_submit(self, actor, notice_id, body):
        """Append a recipient work report to a notice."""
        self._require(actor)
        body = text(body, "متن گزارش")
        with self.db.transaction() as conn:
            notice_id = whole(notice_id, "شناسه اعلان", 1)
            if conn.execute("SELECT 1 FROM notification_recipients WHERE notice_id=? AND user_id=?",
                            (notice_id, actor["user_id"])).fetchone() is None:
                raise PermissionDenied("شما گیرندهٔ این اعلان نیستید.")
            conn.execute(
                "INSERT INTO work_reports(notice_id,author_id,body,submitted_at) VALUES (?,?,?,?)",
                (notice_id, actor["user_id"], body, now_text()))
            audit(conn, actor, "work_report", "ارسال گزارش کاری به مدیر")
