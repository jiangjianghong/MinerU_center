# tests/test_compat_query_api.py
import httpx
from httpx import ASGITransport
from app import main
from app.main import app


def _client():
    return httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def test_get_tasks_result_from_db(monkeypatch):
    async def fake_get_task(task_id, *, include_result=True):
        return {
            "id": task_id,
            "status": "completed",
            "error": None,
            "created_at": None,
            "started_at": None,
            "completed_at": None,
            "file_name": "a.pdf",
            "file_names": ["a"],
            "backend": "vlm-engine",
            "version": "3.4.5",
            "result_path": None,
            "result_content_type": None,
            "response_format_zip": False,
            "result_expired": False,
            "result": (
                {"backend": "vlm-engine", "version": "3.4.5", "results": {"a": {"md_content": "# x"}}}
                if include_result
                else None
            ),
        }

    monkeypatch.setattr(main.database, "get_task", fake_get_task)
    monkeypatch.setattr(main.queue_manager, "get", lambda tid: None)
    monkeypatch.setattr(main.scheduler, "get_running_task", lambda tid: None)

    async with _client() as c:
        r = await c.get("/tasks/abc/result")
    assert r.status_code == 200
    body = r.json()
    assert body == {
        "backend": "vlm-engine",
        "version": "3.4.5",
        "results": {"a": {"md_content": "# x"}},
    }


async def test_get_task_status_omits_results_and_version(monkeypatch):
    async def fake_get_task(task_id, *, include_result=True):
        return {
            "id": task_id,
            "status": "processing",
            "error": None,
            "created_at": None,
            "started_at": None,
            "completed_at": None,
            "file_name": "a.pdf",
            "file_names": ["a"],
            "backend": "auto",
            "result_expired": False,
            "result": None,
        }

    monkeypatch.setattr(main.database, "get_task", fake_get_task)
    monkeypatch.setattr(main.queue_manager, "get", lambda tid: None)
    monkeypatch.setattr(main.scheduler, "get_running_task", lambda tid: None)

    async with _client() as c:
        r = await c.get("/tasks/xyz")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "processing"
    assert body["queued_ahead"] == 0
    assert "results" not in body
    assert "version" not in body


async def test_get_task_result_processing_returns_202(monkeypatch):
    async def fake_get_task(task_id, *, include_result=True):
        return {
            "id": task_id,
            "status": "processing",
            "error": None,
            "created_at": None,
            "started_at": None,
            "completed_at": None,
            "file_name": "a.pdf",
            "file_names": ["a"],
            "backend": "auto",
            "result_expired": False,
            "result": None,
        }

    monkeypatch.setattr(main.database, "get_task", fake_get_task)
    monkeypatch.setattr(main.queue_manager, "get", lambda tid: None)
    monkeypatch.setattr(main.scheduler, "get_running_task", lambda tid: None)

    async with _client() as c:
        r = await c.get("/tasks/xyz/result")
    assert r.status_code == 202
    assert r.json()["message"] == "Task result is not ready yet"


async def test_get_task_not_found(monkeypatch):
    async def fake_get_task(task_id, *, include_result=True):
        return None

    monkeypatch.setattr(main.database, "get_task", fake_get_task)
    monkeypatch.setattr(main.queue_manager, "get", lambda tid: None)
    monkeypatch.setattr(main.scheduler, "get_running_task", lambda tid: None)
    async with _client() as c:
        r = await c.get("/tasks/none")
    assert r.status_code == 404
