import asyncio
import httpx
import pytest
from httpx import ASGITransport

from app.main import app
from app.api import tasks as tasks_api
from app.models.task import Task, TaskStatus
from app.services import debug_store, task_store


@pytest.fixture(autouse=True)
def _isolate_tasks_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(task_store, "TASKS_DIR", str(tmp_path / "tasks"))


class FakeQueue:
    def __init__(self, size=0):
        self._size = size
    def size(self):
        return self._size
    def enqueue(self, task):
        return 1
    def get(self, task_id):
        return None
    def get_position(self, task_id):
        return None


class FakeScheduler:
    def __init__(self, result=None, status=TaskStatus.COMPLETED, error=None):
        self._result, self._status, self._error = result, status, error
    def pre_register_task_future(self, task_id):
        pass
    async def wait_for_task(self, task_id):
        t = Task(payload={"file_name": "a.pdf"})
        t.status, t.result, t.error = self._status, self._result, self._error
        return t
    def get_running_task(self, task_id):
        return None


def _override(sched, queue):
    app.dependency_overrides[tasks_api.get_scheduler] = lambda: sched
    app.dependency_overrides[tasks_api.get_queue_manager] = lambda: queue


async def _ac():
    return httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
async def test_submit_and_poll_returns_result(monkeypatch):
    async def noop_save(**kwargs):
        pass
    monkeypatch.setattr("app.api.debug.database.save_task", noop_save)
    debug_store.clear()
    _override(FakeScheduler(result={"results": {"a": {"md_content": "# Hi"}}}), FakeQueue())
    try:
        async with await _ac() as ac:
            files = {"file": ("a.pdf", b"%PDF-1.4 fake", "application/pdf")}
            r = await ac.post("/api/debug/tasks", files=files, data={"priority": "5"})
            assert r.status_code == 200
            task_id = r.json()["task_id"]
            data = {}
            for _ in range(20):
                await asyncio.sleep(0)
                data = (await ac.get(f"/api/debug/tasks/{task_id}")).json()
                if data["status"] == "completed":
                    break
            assert data["status"] == "completed"
            assert data["result"]["results"]["a"]["md_content"] == "# Hi"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_queue_full_returns_429(monkeypatch):
    async def noop_save(**kwargs):
        pass
    monkeypatch.setattr("app.api.debug.database.save_task", noop_save)
    debug_store.clear()
    _override(FakeScheduler(), FakeQueue(size=1000))
    try:
        async with await _ac() as ac:
            r = await ac.post("/api/debug/tasks", files={"file": ("a.pdf", b"x", "application/pdf")})
            assert r.status_code == 429
    finally:
        app.dependency_overrides.clear()


def test_upload_limit_is_one_gib():
    from app.api.debug import MAX_UPLOAD_BYTES
    assert MAX_UPLOAD_BYTES == 1024 * 1024 * 1024


@pytest.mark.asyncio
async def test_file_at_size_limit_is_accepted(monkeypatch):
    async def noop_save(**kwargs):
        pass
    monkeypatch.setattr("app.api.debug.database.save_task", noop_save)
    monkeypatch.setattr("app.api.debug.MAX_UPLOAD_BYTES", 4)
    debug_store.clear()
    _override(FakeScheduler(), FakeQueue())
    try:
        async with await _ac() as ac:
            r = await ac.post("/api/debug/tasks", files={"file": ("a.pdf", b"1234", "application/pdf")})
            assert r.status_code == 200
            await asyncio.sleep(0)
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_file_too_large_returns_413(monkeypatch):
    async def noop_save(**kwargs):
        pass
    monkeypatch.setattr("app.api.debug.database.save_task", noop_save)
    monkeypatch.setattr("app.api.debug.MAX_UPLOAD_BYTES", 4)
    debug_store.clear()
    _override(FakeScheduler(), FakeQueue())
    try:
        async with await _ac() as ac:
            r = await ac.post("/api/debug/tasks", files={"file": ("a.pdf", b"12345", "application/pdf")})
            assert r.status_code == 413
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_unknown_task_returns_404():
    debug_store.clear()
    _override(FakeScheduler(), FakeQueue())
    try:
        async with await _ac() as ac:
            r = await ac.get("/api/debug/tasks/nope")
            assert r.status_code == 404
    finally:
        app.dependency_overrides.clear()
