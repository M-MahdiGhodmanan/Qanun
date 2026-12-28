"""Shared service base: database ownership and role-based access control (RBAC)."""

from __future__ import annotations

from .common import PermissionDenied


class ServiceBase:
    """Common dependencies and authorization gate for all domain mixins."""

    def __init__(self, db):
        # The Database object owns locking and transaction boundaries.
        self.db = db

    def _require(self, actor, *roles, allow_manager=True, allow_patient=False):
        """Authorize an actor against the requested roles.

        Patients are denied unless explicitly allowed. Managers bypass role
        checks when allow_manager is true. With no roles and allow_manager=False,
        this gate only rejects anonymous/patient actors; the caller must then
        enforce a stricter manager-only policy itself.
        """
        if not actor or not actor.get("user_id"):
            raise PermissionDenied("ابتدا وارد سامانه شوید.")
        # Revalidate against the database so deactivation, deletion, role
        # changes, and credential changes (auth_version bump) take effect on
        # the very next service call, not at session expiry. Manager and
        # patient rows are always active by invariant.
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE user_id=?", (actor["user_id"],)).fetchone()
        if row is None:
            raise PermissionDenied("نشست شما منقضی شده است. دوباره وارد شوید.")
        if row["role"] not in ("manager", "patient") and row["is_active"] != 1:
            raise PermissionDenied("نشست شما منقضی شده است. دوباره وارد شوید.")
        if actor.get("auth_version") is not None and \
                actor["auth_version"] != row["auth_version"]:
            raise PermissionDenied("نشست شما منقضی شده است. دوباره وارد شوید.")
        actor.update({"role": row["role"], "full_name": row["full_name"],
                      "username": row["username"],
                      "auth_version": row["auth_version"],
                      "is_active": row["is_active"]})
        if actor["role"] == "patient" and not allow_patient:
            raise PermissionDenied("این بخش برای بیماران در دسترس نیست.")
        if allow_manager and actor["role"] == "manager":
            return actor
        if roles and actor["role"] not in roles:
            raise PermissionDenied("شما به این عملیات دسترسی ندارید.")
        return actor
