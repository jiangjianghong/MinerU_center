import asyncio
import httpx
import pytest
from httpx import ASGITransport

from app.main import app
from app.api import debug as debug_api, tasks as tasks_api
from app.models.config import CenterConfig
from app.models.instance import InstanceStatus
from app.models.task import Task, TaskStatus
from app.services import debug_store, task_store
from app.services.instance_pool import InstancePool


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


@pytest.mark.asyncio
async def test_debug_pinned_instance_validation_and_defaults(monkeypatch):
    async def noop_save(**kwargs):
        pass

    monkeypatch.setattr("app.api.debug.database.save_task", noop_save)
    debug_store.clear()

    pool = InstancePool()
    online = pool.add_instance("http://node1", "Node-1")
    pool.set_status(online.id, InstanceStatus.IDLE)
    offline = pool.add_instance("http://node2", "Node-2")
    pool.set_status(offline.id, InstanceStatus.OFFLINE)
    disabled = pool.add_instance("http://node3", "Node-3")
    pool.set_status(disabled.id, InstanceStatus.IDLE)
    pool.disable_instance(disabled.id)

    enqueued: list[Task] = []

    class CaptureQueue(FakeQueue):
        def enqueue(self, task):
            enqueued.append(task)
            return 1

        def get(self, task_id):
            return next((t for t in enqueued if t.id == task_id), None)

        def get_position(self, task_id):
            return 1

    class PendingScheduler(FakeScheduler):
        async def wait_for_task(self, task_id):
            await asyncio.sleep(10)
            return None

    _override(PendingScheduler(), CaptureQueue())
    app.dependency_overrides[debug_api.get_instance_pool] = lambda: pool
    app.dependency_overrides[tasks_api.get_config] = lambda: CenterConfig()
    try:
        async with await _ac() as ac:
            files = {"file": ("doc.pdf", b"%PDF", "application/pdf")}

            # 1. Missing instance_id -> 404
            r_missing = await ac.post("/api/debug/tasks", files=files, data={"instance_id": "no-such-id"})
            assert r_missing.status_code == 404

            # 2. Offline / disabled instance -> 400
            r_offline = await ac.post("/api/debug/tasks", files=files, data={"instance_id": offline.id})
            assert r_offline.status_code == 400
            r_disabled = await ac.post("/api/debug/tasks", files=files, data={"instance_id": disabled.id})
            assert r_disabled.status_code == 400

            # 3. Valid instance_id, omitted backend & blank lang_list -> 200 with defaults & target_instance_id
            r_ok = await ac.post(
                "/api/debug/tasks",
                files=files,
                data={"instance_id": online.id, "lang_list": ""},
            )
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body["instance_id"] == online.id
            assert body["instance_name"] == "Node-1"

            queued = enqueued[-1]
            assert queued.target_instance_id == online.id
            assert queued.backend == "auto"
            assert queued.payload["lang_list"] == ["ch"]

            r_poll = await ac.get(f"/api/debug/tasks/{body['task_id']}")
            assert r_poll.status_code == 200
            poll_body = r_poll.json()
            assert poll_body["instance_id"] == online.id
            assert poll_body["instance_name"] == "Node-1"
    finally:
        for task in list(debug_api._capture_tasks):
            task.cancel()
        app.dependency_overrides.clear()
