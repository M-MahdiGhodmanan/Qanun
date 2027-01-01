"""Reusability tests for Qanun: shared components across local, RPC and UI paths."""
import ast
from pathlib import Path

from server import Api
from service import Service

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return path.read_text(encoding="utf-8", errors="ignore")


def test_reu01_service_reuses_core_mixins():
    bases = Service.__bases__
    assert len(bases) >= 8


def test_reu02_public_service_api_surface_is_reusable():
    publics = [name for name in dir(Service) if not name.startswith("_") and callable(getattr(Service, name))]
    assert len(publics) >= 40


def test_reu03_api_dispatch_reusable_without_socket(service):
    api = Api(service.db, service)
    login = api.dispatch(None, "auth.login", {"username": "pharmacist", "password": "pharma123"}, context={"local_only": True})
    assert login["ok"] is True
    token = login["data"]["token"]
    result = api.dispatch(token, "drugs.list", {}, context={"local_only": True})
    assert result["ok"] is True
    assert result["data"]


def test_reu04_generic_dotted_command_mapping(service):
    api = Api(service.db, service)
    login = api.dispatch(None, "auth.login", {"username": "pharmacist", "password": "pharma123"}, context={"local_only": True})
    token = login["data"]["token"]
    quote = api.dispatch(token, "sales.quote", {"items": [{"drug_id": 1, "quantity": 1}]}, context={"local_only": True})
    assert quote["ok"] is True


def test_reu05_shared_ui_helpers_reused_by_pages():
    count = 0
    for path in (ROOT / "ui").glob("*.py"):
        text = read(path)
        if "from .common import" in text or "from ui.common import" in text:
            count += 1
    assert count >= 3


def test_reu06_shared_validation_helpers_reused_by_core():
    count = 0
    for path in (ROOT / "core").glob("*.py"):
        if path.name == "common.py":
            continue
        text = read(path)
        if "from .common import" in text or "whole(" in text or "text(" in text:
            count += 1
    assert count >= 5


def test_reu07_database_context_managers_reusable(service):
    with service.db.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= 0
    with service.db.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM drugs").fetchone()[0] >= 0


def test_reu08_database_guard_triggers_reused():
    schema = read(ROOT / "schema.sql").upper()
    assert schema.count("CREATE TRIGGER") >= 20


def test_reu09_http_transport_helper_reused():
    assert "open_direct" in read(ROOT / "client.py")
    assert "open_direct" in read(ROOT / "server.py")
    assert (ROOT / "http_transport.py").exists()


def test_reu10_central_ui_theme_reused():
    assert (ROOT / "ui_theme.py").exists()
    combined = "".join(read(p) for p in (ROOT / "ui").glob("*.py"))
    assert "theme" in combined.lower()
