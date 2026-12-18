"""Tests for 2x3 upstream protocol routing, scheduler cancellation, priority order, and cleanup."""

import asyncio
from datetime import timedelta
import json
from pathlib import Path

import pytest

from app.models.config import CenterConfig
from app.models.instance import InstanceStatus
from app.models.task import Task, TaskStatus
from app.services import database, task_store
from app.services.instance_pool import InstancePool
from app.services.queue_manager import QueueManager
from app.services.scheduler import Scheduler
from app.services.upstream import (
    NonRetryableUpstreamError,
    UpstreamResult,
    resolve_upstream_protocol_name,
)
from app.utils.time import to_utc_iso, utc_now


async def _noop(*args, **kwargs):
    return None


@pytest.mark.parametrize(
    "instance_protocol,is_async,expected",
    [
        ("file_parse", False, "file_parse"),
        ("file_parse", True, "mineru_async"),
        ("mineru_async", False, "mineru_async"),
        ("mineru_async", True, "mineru_async"),
        ("async_gateway", False, "async_gateway"),
        ("async_gateway", True, "async_gateway"),
        (None, False, "mineru_async"),
        ("unknown", True, "mineru_async"),
    ],
)
def test_protocol_routing_matrix(instance_protocol, is_async, expected):
    assert resolve_upstream_protocol_name(instance_protocol, is_async=is_async) == expected


def test_queue_manager_orders_highest_priority_first():
    q = QueueManager()
    low = Task(id="low", priority=1, payload={})
    high = Task(id="high", priority=9, payload={})
    mid = Task(id="mid", priority=5, payload={})
    q.enqueue(low)
    q.enqueue(high)
    q.enqueue(mid)

    assert [t.id for t in q.get_all()] == ["high", "mid", "low"]
    assert q.get_position("high") == 1
    assert q.get_position("mid") == 2
    assert q.get_position("low") == 3
    assert q.get_queued_ahead("high") == 0
    assert q.get_queued_ahead("mid") == 1
    assert q.get_queued_ahead("low") == 2


async def test_scheduler_non_retryable_error_fails_without_retry(monkeypatch):
    monkeypatch.setattr("app.services.scheduler.database.update_task_status", _noop)
    pool = InstancePool()
    inst = pool.add_instance("http://node", "n1", protocol="file_parse")
    pool.set_status(inst.id, InstanceStatus.IDLE)
    pool.assign_task(inst.id, "t1")
    sched = Scheduler(QueueManager(), pool, CenterConfig(max_retries=3))
    task = Task(id="t1", payload={"file_name": "a.pdf"}, is_async=True)
    task.instance_id = inst.id

    class UnsupportedProtocol:
        async def execute(self, *args, **kwargs):
            raise NonRetryableUpstreamError("Upstream does not support async /tasks")

    seen_proto = []

    def fake_get_protocol(name):
        seen_proto.append(name)
        return UnsupportedProtocol()

    monkeypatch.setattr("app.services.scheduler.get_protocol", fake_get_protocol)
    await sched._execute_task(task, inst.id)

    assert seen_proto == ["mineru_async"]
    assert task.status == TaskStatus.FAILED
    assert task.retry_count == 0
    assert sched.queue.size() == 0


async def test_scheduler_persists_db_before_dropping_running_task(tmp_path, monkeypatch):
    monkeypatch.setattr(task_store, "TASKS_DIR", str(tmp_path / "tasks"))
    up_dir = Path(task_store.TASKS_DIR) / "t-persist" / "uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    (up_dir / "a.pdf").write_bytes(b"PDF")

    pool = InstancePool()
    inst = pool.add_instance("http://node", "n1")
    sched = Scheduler(QueueManager(), pool, CenterConfig())
    task = Task(id="t-persist", payload={"uploads": [{"path": "t-persist/uploads/a.pdf"}]})
    sched._running_tasks[task.id] = task

    observed_in_running = []

    async def fake_update(task_id, status, **kwargs):
        observed_in_running.append((status, sched.get_running_task(task_id) is task))

    monkeypatch.setattr("app.services.scheduler.database.update_task_status", fake_update)

    res = UpstreamResult(
        result_path="t-persist/result.json",
        content_type="application/json",
        size=10,
        backend="hybrid-engine",
        version="3.4.5",
        file_names=["a"],
    )
    await sched._handle_task_success(task, res)

    assert observed_in_running == [("completed", True)]
    assert sched.get_running_task(task.id) is None
    assert not up_dir.exists()


async def test_cancel_running_and_queued_tasks_wakes_sync_waiters(tmp_path, monkeypatch):
    monkeypatch.setattr(task_store, "TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setattr("app.services.scheduler.database.update_task_status", _noop)

    pool = InstancePool()
    inst = pool.add_instance("http://node", "n1")
    pool.set_status(inst.id, InstanceStatus.IDLE)
    queue = QueueManager()
    sched = Scheduler(queue, pool, CenterConfig())

    # 1. Queued task cancellation wakes waiter
    t_q = Task(id="q-cancel", payload={})
    sched.pre_register_task_future(t_q.id)
    queue.enqueue(t_q)
    waiter_q = asyncio.create_task(sched.wait_for_task(t_q.id))
    await asyncio.sleep(0)
    assert await sched.cancel_task(t_q.id) is True
    done_q = await waiter_q
    assert done_q.status == TaskStatus.CANCELLED

    # 2. Running task cancellation cancels execution coroutine and blocks overwrite
    started = asyncio.Event()
    finished = asyncio.Event()

    class SlowProtocol:
        async def execute(self, *args, **kwargs):
            started.set()
            try:
                await asyncio.sleep(10)
            finally:
                finished.set()
            return {}

    monkeypatch.setattr("app.services.scheduler.get_protocol", lambda name: SlowProtocol())
    t_r = Task(id="r-cancel", payload={})
    sched.pre_register_task_future(t_r.id)
    waiter_r = asyncio.create_task(sched.wait_for_task(t_r.id))
    await sched._dispatch_task(t_r, inst.id)
    await started.wait()

    assert await sched.cancel_task(t_r.id) is True
    await finished.wait()
    done_r = await waiter_r
    assert done_r.status == TaskStatus.CANCELLED
    assert sched.get_running_task(t_r.id) is None


async def test_cleanup_expired_tasks_removes_dir_and_marks_db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "exp.db"))
    monkeypatch.setattr(task_store, "TASKS_DIR", str(tmp_path / "tasks"))
    await database.init_database()

    old_dir = Path(task_store.TASKS_DIR) / "old-1"
    old_dir.mkdir(parents=True, exist_ok=True)
    (old_dir / "result.json").write_text("{}", encoding="utf-8")

    fresh_dir = Path(task_store.TASKS_DIR) / "fresh-1"
    fresh_dir.mkdir(parents=True, exist_ok=True)
    (fresh_dir / "result.json").write_text("{}", encoding="utf-8")

    old_ts = to_utc_iso(utc_now() - timedelta(hours=2))
    fresh_ts = to_utc_iso(utc_now() - timedelta(minutes=5))

    await database.save_task("old-1", "completed", 5, {}, "a.pdf", old_ts)
    await database.update_task_status(
        "old-1", "completed", completed_at=old_ts, result_path="old-1/result.json"
    )
    await database.save_task("fresh-1", "completed", 5, {}, "b.pdf", fresh_ts)
    await database.update_task_status(
        "fresh-1", "completed", completed_at=fresh_ts, result_path="fresh-1/result.json"
    )

    sched = Scheduler(QueueManager(), InstancePool(), CenterConfig())
    sched._retention_seconds = 3600
    cleaned = await sched.cleanup_expired_tasks()

    assert cleaned == 1
    assert not old_dir.exists()
    assert fresh_dir.exists()
    assert (await database.get_task("old-1", include_result=False))["result_expired"] is True
    assert (await database.get_task("fresh-1", include_result=False))["result_expired"] is False


async def test_stream_merged_json_result_handles_empty_and_normal_objects(tmp_path):
    empty_file = tmp_path / "empty.json"
    empty_file.write_text("  {} \n", encoding="utf-8")
    r_empty = await task_store.stream_merged_json_result(
        {"task_id": "t1", "status": "completed", "backend": "auto"},
        empty_file,
        has_backend=False,
    )
    assert json.loads(r_empty.body.decode("utf-8")) == {
        "task_id": "t1",
        "status": "completed",
        "backend": "auto",
        "version": None,
        "results": {},
    }

    normal_file = tmp_path / "normal.json"
    normal_file.write_text(
        json.dumps({"backend": "hybrid-engine", "version": "3.4.5", "results": {"a": {"md_content": "# ok"}}}),
        encoding="utf-8",
    )
    r_normal = await task_store.stream_merged_json_result(
        {"task_id": "t2", "status": "completed", "backend": "hybrid-engine"},
        normal_file,
        has_backend=True,
    )
    chunks = [chunk async for chunk in r_normal.body_iterator]
    raw = b"".join(chunks)
    assert len(raw) == int(r_normal.headers["content-length"])
    parsed = json.loads(raw.decode("utf-8"))
    assert parsed["task_id"] == "t2"
    assert parsed["backend"] == "hybrid-engine"
    assert parsed["results"]["a"]["md_content"] == "# ok"


async def test_scheduler_pinned_target_avoids_head_of_line_blocking_and_handles_missing(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "pinned.db"))
    await database.init_database()

    pool = InstancePool()
    node_a = pool.add_instance("http://node-a", "A", max_concurrency=1)
    node_b = pool.add_instance("http://node-b", "B", max_concurrency=1)
    pool.set_status(node_a.id, InstanceStatus.IDLE)
    pool.set_status(node_b.id, InstanceStatus.IDLE)
    # Occupy Node A's single slot
    pool.assign_task(node_a.id, "occupying-task")

    queue = QueueManager()
    sched = Scheduler(queue, pool, CenterConfig(max_retries=2))

    dispatched: list[tuple[str, str]] = []

    async def fake_dispatch(task, instance_id):
        dispatched.append((task.id, instance_id))
        queue.remove(task.id)

    monkeypatch.setattr(sched, "_dispatch_task", fake_dispatch)

    # High priority task pinned to busy Node A should NOT block lower priority unpinned task
    t_pinned = Task(id="pinned-a", priority=9, payload={"file_name": "a.pdf"}, target_instance_id=node_a.id)
    t_free = Task(id="free-any", priority=1, payload={"file_name": "b.pdf"})
    t_gone = Task(id="pinned-gone", priority=5, payload={"file_name": "c.pdf"}, target_instance_id="missing-id")
    sched.pre_register_task_future(t_gone.id)
    waiter_gone = asyncio.create_task(sched.wait_for_task(t_gone.id))

    queue.enqueue(t_pinned)
    queue.enqueue(t_free)
    queue.enqueue(t_gone)

    await sched._dispatch_pending_tasks()

    assert dispatched == [("free-any", node_b.id)]
    assert queue.get("pinned-a") is not None
    assert queue.get("pinned-gone") is None

    failed_task = await waiter_gone
    assert failed_task.status == TaskStatus.FAILED
    assert failed_task.retry_count == 0
    assert "missing-id" in (failed_task.error or "")
