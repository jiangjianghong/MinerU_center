# tests/test_scheduler_protocol.py
import pytest
from app.services.queue_manager import QueueManager
from app.services.instance_pool import InstancePool
from app.services.scheduler import Scheduler
from app.models.config import CenterConfig
from app.models.task import Task
from app.models.instance import InstanceStatus


class _FakeProtocol:
    def __init__(self):
        self.seen = None
    async def execute(self, instance, payload, *, timeout, **kwargs):
        self.seen = instance
        return {"backend": instance.backend, "version": "x",
                "results": {"a": {"md_content": "# done"}}}
    async def health_check(self, instance, timeout):
        return True


async def test_execute_task_uses_protocol_from_instance(monkeypatch):
    fake = _FakeProtocol()
    monkeypatch.setattr("app.services.scheduler.get_protocol", lambda name: fake)
    monkeypatch.setattr("app.services.scheduler.database.update_task_status", _noop)

    pool = InstancePool()
    inst = pool.add_instance(url="http://gw", name="gw", protocol="async_gateway",
                             api_key="sk", model="M")
    pool.set_status(inst.id, InstanceStatus.IDLE)
    queue = QueueManager()
    sched = Scheduler(queue, pool, CenterConfig())

    task = Task(payload={"file_name": "a.pdf", "file_base64": ""})
    await sched._execute_task(task, inst.id)

    assert fake.seen.id == inst.id          # 用了该实例的协议
    assert task.result["results"]["a"]["md_content"] == "# done"


async def _noop(*a, **k):
    return None
