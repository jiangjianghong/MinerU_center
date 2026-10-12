# tests/test_tasks_api_envelope.py
import httpx
import pytest
from httpx import ASGITransport
from app import main
from app.main import app


def _client():
    return httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_async_submit_returns_pending_envelope(monkeypatch):
    async def noop_save(**kwargs):
        return None
    monkeypatch.setattr(main.database, "save_task", noop_save)
    # 无实例 → 任务停留 pending；异步立即返回
    async with _client() as c:
        r = await c.post("/api/tasks", json={"async": True, "payload": {"file_name": "a.pdf"}})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "pending"
    assert "task_id" in body
    assert body["status_url"].endswith(f"/tasks/{body['task_id']}")
    assert body["results"] == {}
