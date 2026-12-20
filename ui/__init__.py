"""Qanun desktop client package.

The package keeps the original ``from ui import MainWindow`` entry point while
grouping pages, dialogs, shared widgets, and the shell into focused modules.
"""

from .admin import AuditPage, BackupPage, UsersPage
from .catalog import AlternativesDialog, BatchDialog, CatalogPage
from .common import (
    CATEGORY_NAMES, CONDITION_NAMES, DIRECTION_NAMES, LATIN_DIGITS,
    LAST_SERVER_ID_KEY, LAST_SERVER_URL_KEY, LOCATION_KIND_NAMES,
    OPERATION_NAMES, OUTCOME_NAMES, PERSIAN_DIGITS, ROLE_NAMES, WASTE_NAMES,
    Form, Page, base_url, digits_of, fa, fill_combo, fill_table,
    format_server, load_last_server, make_table, money, optional_int,
    print_invoice, save_last_server, selected_row, tint_expiry, to_int,
)
from .login import DashboardPage, LoginPage
from .messages import MessagesPage
from .reports import ReportsPage
from .sales import InvoiceDialog, InvoicesPage, SalePage, WastePage
from .stock import StockPage
from .tables import (
    BATCH_COLUMNS, CATALOG_COLUMNS, INVOICE_COLUMNS, SALE_COLUMNS,
    WASTE_COLUMNS,
)
from .window import ICON_NAMES, NAV, MainWindow

__all__ = [
    "AlternativesDialog", "AuditPage", "BATCH_COLUMNS", "BackupPage",
    "BatchDialog", "CATALOG_COLUMNS", "CATEGORY_NAMES", "CONDITION_NAMES",
    "CatalogPage", "DIRECTION_NAMES", "DashboardPage", "Form",
    "ICON_NAMES", "INVOICE_COLUMNS", "InvoiceDialog", "InvoicesPage",
    "LATIN_DIGITS", "LOCATION_KIND_NAMES", "LoginPage", "MainWindow",
    "LAST_SERVER_ID_KEY", "LAST_SERVER_URL_KEY", "MessagesPage", "NAV",
    "OPERATION_NAMES", "OUTCOME_NAMES",
    "PERSIAN_DIGITS", "Page", "ROLE_NAMES", "ReportsPage", "SALE_COLUMNS",
    "SalePage", "StockPage", "UsersPage", "WASTE_COLUMNS", "WASTE_NAMES",
    "WastePage", "base_url", "digits_of", "fa", "fill_combo", "fill_table",
    "format_server", "load_last_server", "make_table", "money", "optional_int",
    "print_invoice", "save_last_server", "selected_row", "tint_expiry", "to_int",
]
