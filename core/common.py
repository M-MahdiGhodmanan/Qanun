"""Shared domain errors, validation helpers, and audit trail utilities.

User-visible messages stay in Persian to preserve the public API contract.
"""

from __future__ import annotations

from database import now_text


# Roles that can be managed from the staff users page. The manager account is
# deliberately excluded: it is created and authenticated only by the local
# admin flow, and each database may contain at most one manager.
STAFF_ROLES = ("pharmacist", "warehouseKeeper")
ALL_STAFF_ROLES = ("manager", *STAFF_ROLES)
CATEGORIES = ("OTC", "prescription", "controlled")


class QanunError(ValueError):
    """Base class for expected, user-facing business rule violations."""


class PermissionDenied(QanunError):
    """Raised when the authenticated actor lacks the required role."""


class StockShortage(QanunError):
    """Sale cannot be fulfilled; ``alternatives`` carries substitute options."""

    def __init__(self, message, alternatives=()):
        """Preserve the shortage message and expose substitute drug rows."""
        super().__init__(message)
        self.alternatives = list(alternatives)


def whole(value, label, minimum=0):
    """Coerce a non-negative integer field and reject booleans or unsafe values."""
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise QanunError(f"{label} باید عدد صحیح و حداقل {minimum} باشد.")
    return value


def text(value, label):
    """Return stripped text, rejecting empty or non-string values."""
    if not isinstance(value, str) or not value.strip():
        raise QanunError(f"{label} را وارد کنید.")
    return value.strip()


def public_user(row):
    """Return only the non-sensitive fields of a user row."""
    keys = row.keys()
    return {"user_id": row["user_id"], "role": row["role"], "full_name": row["full_name"],
            "username": row["username"], "national_id": row["national_id"],
            "is_active": row["is_active"] if "is_active" in keys else 1,
            "auth_version": row["auth_version"] if "auth_version" in keys else 0}


def audit(conn, actor, operation, description, receipt_id=None, drug_id=None, delta=None, when=None):
    """Append an immutable audit event inside the current transaction.

    A quantity delta must reference a receipt so every stock movement remains
    traceable to a batch.
    """
    if delta is not None and receipt_id is None:
        raise QanunError("تغییر موجودی باید به یک سری متصل باشد.")
    conn.execute(
        """INSERT INTO audit_events(actor_id,receipt_id,drug_id,occurred_at,operation_type,
           description,quantity_delta) VALUES (?,?,?,?,?,?,?)""",
        (actor["user_id"], receipt_id, drug_id, when or now_text(), operation, description, delta))
