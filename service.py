"""Stable facade for Qanun business rules.

The implementation lives in focused mixins under ``core``. This module keeps
the original flat ``Service`` API, exception names, and helper exports so the
RPC server, GUI, and tests remain source-compatible after the refactor.
"""

from __future__ import annotations

from core.auth import AuthMixin
from core.backup import BackupMixin
from core.catalog import CatalogMixin
from core.common import (
    CATEGORIES,
    PermissionDenied,
    QanunError,
    STAFF_ROLES,
    StockShortage,
    audit,
    public_user,
    text,
    whole,
)
from core.demo import DemoMixin
from core.notices import NoticesMixin
from core.reports import ReportsMixin
from core.sales import SalesMixin
from core.stock import StockMixin
from core.waste import WasteMixin
from core.warehouse import WarehouseMixin


class Service(
    AuthMixin,
    CatalogMixin,
    WarehouseMixin,
    StockMixin,
    SalesMixin,
    WasteMixin,
    ReportsMixin,
    NoticesMixin,
    BackupMixin,
    DemoMixin,
):
    """Composition root exposing all business operations through one facade.

    ``ServiceBase`` supplies ``db`` and ``_require``; each mixin contributes
    one cohesive set of operations without changing the public method names.
    """
