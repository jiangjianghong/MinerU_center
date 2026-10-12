# tests/test_instance_concurrency_model.py
from app.models.instance import MinerUInstance


def test_defaults_backward_compatible():
    inst = MinerUInstance(name="n", url="http://x")
    assert inst.max_concurrency == 1
    assert inst.schedule_priority == 0
    assert inst.active_task_ids == set()
    assert inst.active_task_count == 0


def test_active_task_count_tracks_set():
    inst = MinerUInstance(name="n", url="http://x", active_task_ids={"a", "b"})
    assert inst.active_task_count == 2


def test_accepts_custom_concurrency_and_priority():
    inst = MinerUInstance(name="n", url="http://x", max_concurrency=4, schedule_priority=10)
    assert inst.max_concurrency == 4
    assert inst.schedule_priority == 10
