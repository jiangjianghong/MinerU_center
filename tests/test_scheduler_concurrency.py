import asyncio

import pytest

from app.models.config import CenterConfig
from app.models.instance import InstanceStatus
from app.models.task import Task, TaskStatus
from app.services.instance_pool import InstancePool
from app.services.queue_manager import QueueManager
from app.services.scheduler import Scheduler


async def _noop(*args, **kwargs):
    pass


@pytest.mark.parametrize('strategy,expected', [
    ('least_loaded', ['a', 'b', 'a', 'b']),
    ('fill_first', ['a', 'a', 'b', 'b']),
    ('round_robin', ['a', 'b', 'a', 'b']),
])
async def test_dispatch_fills_capacity_across_nodes(monkeypatch, strategy, expected):
    monkeypatch.setattr('app.services.scheduler.database.update_task_status', _noop)
    pool = InstancePool()
    for name in ('a', 'b'):
        inst = pool.add_instance('http://' + name, name, max_concurrency=2)
        pool.set_status(inst.id, InstanceStatus.IDLE)
    # Ensure deterministic ID order without relying on UUIDs.
    a, b = sorted(pool.get_all(), key=lambda i: i.id)
    a.name, b.name = 'a', 'b'
    queue = QueueManager()
    for _ in range(5):
        queue.enqueue(Task(payload={}))
    sched = Scheduler(queue, pool, CenterConfig(schedule_strategy=strategy))
    gate = asyncio.Event()
    executions = []

    async def execute(task, iid):
        executions.append(asyncio.current_task())
        await gate.wait()

    monkeypatch.setattr(sched, '_execute_task', execute)
    await sched._dispatch_pending_tasks()
    assert [pool.get_instance(t.instance_id).name for t in sched.get_all_running_tasks()] == expected
    assert [i.active_task_count for i in pool.get_all()] == [2, 2]
    assert queue.size() == 1
    await asyncio.sleep(0)
    gate.set()
    await asyncio.gather(*executions)


@pytest.mark.parametrize('outcome', ['success', 'failure', 'timeout'])
async def test_execution_releases_only_its_own_slot(monkeypatch, outcome):
    monkeypatch.setattr('app.services.scheduler.database.update_task_status', _noop)
    pool = InstancePool()
    inst = pool.add_instance('http://a', 'a', max_concurrency=2)
    task = Task(payload={})
    pool.assign_task(inst.id, task.id)
    pool.assign_task(inst.id, 'other')
    task.instance_id = inst.id
    sched = Scheduler(QueueManager(), pool, CenterConfig(max_retries=0))

    class Protocol:
        async def execute(self, *args, **kwargs):
            if outcome == 'failure':
                raise RuntimeError('failed')
            if outcome == 'timeout':
                raise asyncio.TimeoutError()
            return {}

    monkeypatch.setattr('app.services.scheduler.get_protocol', lambda name: Protocol())
    await sched._execute_task(task, inst.id)
    assert inst.active_task_ids == {'other'}
    assert inst.status == InstanceStatus.BUSY
    assert task.status == {'success': TaskStatus.COMPLETED, 'failure': TaskStatus.FAILED,
                           'timeout': TaskStatus.TIMEOUT}[outcome]


@pytest.mark.parametrize('outcome', ['failure', 'timeout'])
async def test_retry_releases_slot_and_persists_before_requeue(monkeypatch, outcome):
    pool = InstancePool()
    inst = pool.add_instance('http://a', 'a', max_concurrency=2)
    task = Task(payload={})
    task.instance_id = inst.id
    pool.assign_task(inst.id, task.id)
    pool.assign_task(inst.id, 'other')
    sched = Scheduler(QueueManager(), pool, CenterConfig(max_retries=1, retry_delay=1))
    sched._running_tasks[task.id] = task

    class Protocol:
        async def execute(self, *args, **kwargs):
            if outcome == 'timeout':
                raise asyncio.TimeoutError()
            raise RuntimeError('failed')

    persisted = []

    async def persist(tid, status, **kwargs):
        persisted.append((status, set(inst.active_task_ids), sched.queue.get(tid), sched.get_running_task(tid)))

    monkeypatch.setattr('app.services.scheduler.get_protocol', lambda name: Protocol())
    monkeypatch.setattr('app.services.scheduler.database.update_task_status', persist)
    await sched._execute_task(task, inst.id)
    assert persisted == [(TaskStatus.PENDING.value, {'other'}, None, None)]
    assert sched.queue.get(task.id) is task
    assert sched.get_running_task(task.id) is None
    assert inst.active_task_ids == {'other'}
