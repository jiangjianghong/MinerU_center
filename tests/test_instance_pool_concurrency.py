import pytest

from app.models.instance import InstanceStatus
from app.services.instance_pool import InstancePool


def test_add_and_update_concurrency_fields():
    pool = InstancePool()
    inst = pool.add_instance('http://x', 'n', max_concurrency=4, schedule_priority=7)
    assert (inst.max_concurrency, inst.schedule_priority) == (4, 7)
    pool.update_instance(inst.id, max_concurrency=2, schedule_priority=0)
    assert (inst.max_concurrency, inst.schedule_priority) == (2, 0)


def test_assign_and_release_only_one_task():
    pool = InstancePool()
    inst = pool.add_instance('http://x', 'n', max_concurrency=2)
    pool.set_status(inst.id, InstanceStatus.IDLE)
    pool.assign_task(inst.id, 'a')
    assert pool.get_available_instance() is inst
    pool.assign_task(inst.id, 'b')
    assert pool.get_available_instance() is None
    assert inst.total_tasks == 2
    pool.release_task(inst.id, 'a')
    assert inst.active_task_ids == {'b'}
    assert inst.current_task_id == 'b'
    assert inst.status == InstanceStatus.BUSY
    pool.release_task(inst.id, 'b')
    assert inst.status == InstanceStatus.IDLE
    assert inst.current_task_id is None


@pytest.mark.parametrize('status', [InstanceStatus.OFFLINE, InstanceStatus.ERROR, InstanceStatus.DISABLED])
def test_unavailable_nodes_are_excluded(status):
    pool = InstancePool()
    inst = pool.add_instance('http://x', 'n')
    pool.set_status(inst.id, status)
    assert pool.get_available_instance() is None


def test_release_preserves_disabled_and_unhealthy_status():
    pool = InstancePool()
    inst = pool.add_instance('http://x', 'n', max_concurrency=2)
    pool.assign_task(inst.id, 'a')
    pool.disable_instance(inst.id)
    pool.release_task(inst.id, 'a')
    assert inst.status == InstanceStatus.DISABLED
    assert pool.get_available_instance() is None
    pool.enable_instance(inst.id)
    pool.assign_task(inst.id, 'b')
    pool.set_status(inst.id, InstanceStatus.ERROR)
    pool.release_task(inst.id, 'b')
    assert inst.status == InstanceStatus.ERROR


def test_reducing_limit_waits_for_running_tasks():
    pool = InstancePool()
    inst = pool.add_instance('http://x', 'n', max_concurrency=3)
    pool.assign_task(inst.id, 'a')
    pool.assign_task(inst.id, 'b')
    pool.update_instance(inst.id, max_concurrency=1)
    pool.release_task(inst.id, 'a')
    assert pool.get_available_instance() is None
    pool.release_task(inst.id, 'b')
    assert pool.get_available_instance() is inst


async def test_gateway_health_recovery_preserves_busy_status():
    pool = InstancePool()
    inst = pool.add_instance('http://x', 'n', protocol='async_gateway', max_concurrency=2)
    pool.assign_task(inst.id, 'a')
    pool.set_status(inst.id, InstanceStatus.ERROR)
    await pool.health_check()
    assert inst.status == InstanceStatus.BUSY
    assert inst.active_task_ids == {'a'}
