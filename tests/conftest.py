import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from client import Client
from database import Database
from server import Server
from service import Service


@pytest.fixture
def database(tmp_path):
    db = Database(tmp_path / "qanun.sqlite3")
    yield db
    db.close()


@pytest.fixture
def service(database):
    result = Service(database)
    result.seed_demo()
    if not result.auth_admin_status()["configured"]:
        result.auth_admin_setup("admin", "admin123", "مدیر سامانه")
    return result


@pytest.fixture
def manager(service):
    return service.auth_admin_login("admin", "admin123")


@pytest.fixture
def pharmacist(service):
    return service.auth_login("pharmacist", "pharma123")


@pytest.fixture
def warehouse(service):
    return service.auth_login("warehouse", "store123")


@pytest.fixture
def server(tmp_path):
    instance = Server(
        tmp_path / "server.sqlite3",
        port=0,
        demo=True,
        enable_discovery=False,
    ).start()
    if not instance.service.auth_admin_status()["configured"]:
        instance.service.auth_admin_setup("admin", "admin123", "مدیر سامانه")
    yield instance
    instance.stop()


@pytest.fixture
def client(server):
    c = Client(f"http://127.0.0.1:{server.port}")
    c.admin_login("admin", "admin123")
    return c


def drug_id(service, actor, code):
    rows = service.drugs_list(actor, code)
    return next(row["drug_id"] for row in rows if row["drug_code"] == code)
