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
        if actor["role"] == "patient" and not allow_patient:
            raise PermissionDenied("این بخش برای بیماران در دسترس نیست.")
        if allow_manager and actor["role"] == "manager":
            return actor
        if roles and actor["role"] not in roles:
            raise PermissionDenied("شما به این عملیات دسترسی ندارید.")
        return actor
