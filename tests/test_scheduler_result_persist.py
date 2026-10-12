# tests/test_scheduler_result_persist.py
import pytest
from app.services.queue_manager import QueueManager
from app.services.instance_pool import InstancePool
from app.services.scheduler import Scheduler
from app.models.config import CenterConfig
from app.models.task import Task


async def test_handle_success_persists_result(monkeypatch):
    captured = {}

    async def fake_update(task_id, status, **kwargs):
        captured.update(kwargs)
        captured["status"] = status

    monkeypatch.setattr("app.services.scheduler.database.update_task_status", fake_update)

    sched = Scheduler(QueueManager(), InstancePool(), CenterConfig())
    task = Task(payload={"file_name": "a.pdf"})
    result = {"backend": "vlm-engine", "version": "3.4.5",
              "results": {"a": {"md_content": "# x"}}}
    await sched._handle_task_success(task, result)

    assert captured["status"] == "completed"
    assert captured["result"] == result
