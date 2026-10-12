# tests/test_compat_query_api.py
import httpx
import pytest
from httpx import ASGITransport
from app import main
from app.main import app
from app.models.task import Task, TaskStatus


def _client():
    return httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_get_tasks_result_from_db(monkeypatch):
    async def fake_get_task(task_id):
        return {"id": task_id, "status": "completed", "error": None,
                "created_at": None, "started_at": None, "completed_at": None,
                "file_name": "a.pdf",
                "result": {"backend": "vlm-engine", "version": "3.4.5",
                           "results": {"a": {"md_content": "# x"}}}}
    monkeypatch.setattr(main.database, "get_task", fake_get_task)
    monkeypatch.setattr(main.queue_manager, "get", lambda tid: None)
    monkeypatch.setattr(main.scheduler, "get_running_task", lambda tid: None)

    async with _client() as c:
        r = await c.get("/tasks/abc/result")
    assert r.status_code == 200
    body = r.json()
    assert body["task_id"] == "abc"
    assert body["status"] == "completed"
    assert body["results"]["a"]["md_content"] == "# x"
    assert body["result_url"].endswith("/tasks/abc/result")


async def test_get_task_status_omits_results(monkeypatch):
    async def fake_get_task(task_id):
        return {"id": task_id, "status": "processing", "error": None,
                "created_at": None, "started_at": None, "completed_at": None,
                "file_name": "a.pdf", "result": None}
    monkeypatch.setattr(main.database, "get_task", fake_get_task)
    monkeypatch.setattr(main.queue_manager, "get", lambda tid: None)
    monkeypatch.setattr(main.scheduler, "get_running_task", lambda tid: None)

    async with _client() as c:
        r = await c.get("/tasks/xyz")
    assert r.status_code == 200
    assert r.json()["status"] == "processing"
    assert r.json()["results"] == {}


async def test_get_task_not_found(monkeypatch):
    async def fake_get_task(task_id):
        return None
    monkeypatch.setattr(main.database, "get_task", fake_get_task)
    monkeypatch.setattr(main.queue_manager, "get", lambda tid: None)
    monkeypatch.setattr(main.scheduler, "get_running_task", lambda tid: None)
    async with _client() as c:
        r = await c.get("/tasks/none")
    assert r.status_code == 404
