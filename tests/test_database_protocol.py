# tests/test_database_protocol.py
import pytest
from app.services import database


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "t.db"))


async def test_save_and_load_async_gateway_instance(temp_db):
    await database.init_database()
    await database.save_instance(
        instance_id="i1", name="gw", url="http://gw", enabled=True,
        backend="pipeline", protocol="async_gateway",
        api_key="sk-1", model="Mineru-3.4.5-SS", poll_interval=5,
    )
    rows = await database.load_instances()
    row = next(r for r in rows if r["id"] == "i1")
    assert row["protocol"] == "async_gateway"
    assert row["api_key"] == "sk-1"
    assert row["model"] == "Mineru-3.4.5-SS"
    assert row["poll_interval"] == 5


async def test_update_instance_config_updates_protocol_fields(temp_db):
    await database.init_database()
    await database.save_instance(instance_id="i2", name="n", url="http://x")
    await database.update_instance_config(
        "i2", protocol="async_gateway", api_key="sk-2",
        model="M", poll_interval=4,
    )
    row = next(r for r in await database.load_instances() if r["id"] == "i2")
    assert row["protocol"] == "async_gateway"
    assert row["api_key"] == "sk-2"
    assert row["poll_interval"] == 4


async def test_legacy_instance_defaults(temp_db):
    """老实例（无新列值）回落默认。"""
    await database.init_database()
    await database.save_instance(instance_id="i3", name="n", url="http://x")
    row = next(r for r in await database.load_instances() if r["id"] == "i3")
    assert row["protocol"] == "mineru_async"
    assert row["backend"] == "auto"
    assert row["poll_interval"] == 3
