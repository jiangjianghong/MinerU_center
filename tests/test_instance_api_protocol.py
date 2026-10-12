# tests/test_instance_api_protocol.py
import httpx
import pytest
from httpx import ASGITransport
from app.services import database


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "i.db"))
    from app.main import app
    import app.main as main
    main.instance_pool._instances.clear()
    return app


async def test_create_async_gateway_instance_roundtrip(api):
    transport = ASGITransport(app=api)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        await database.init_database()
        r = await c.post("/api/instances", json={
            "name": "gw", "url": "http://gw", "protocol": "async_gateway",
            "api_key": "sk-9", "model": "Mineru-3.4.5-SS", "poll_interval": 5})
        assert r.status_code == 200
        body = r.json()
        assert body["protocol"] == "async_gateway"
        assert body["api_key"] == "sk-9"      # 按需明文回传
        assert body["model"] == "Mineru-3.4.5-SS"
        assert body["poll_interval"] == 5

        iid = body["id"]
        r2 = await c.patch(f"/api/instances/{iid}", json={"poll_interval": 8})
        assert r2.json()["poll_interval"] == 8
