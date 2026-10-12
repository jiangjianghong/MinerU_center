# tests/test_instance_pool_protocol.py
from app.services.instance_pool import InstancePool
from app.models.instance import InstanceStatus


def test_add_instance_stores_protocol_fields():
    pool = InstancePool()
    inst = pool.add_instance(url="http://gw", name="gw", backend="pipeline",
                             protocol="async_gateway", api_key="sk-1",
                             model="M", poll_interval=5)
    assert inst.protocol == "async_gateway"
    assert inst.api_key == "sk-1"
    assert inst.model == "M"
    assert inst.poll_interval == 5


def test_update_instance_updates_protocol_fields():
    pool = InstancePool()
    inst = pool.add_instance(url="http://x", name="n")
    updated = pool.update_instance(inst.id, protocol="async_gateway",
                                   api_key="sk-2", model="M2", poll_interval=4)
    assert updated.protocol == "async_gateway"
    assert updated.api_key == "sk-2"
    assert updated.poll_interval == 4


async def test_health_check_marks_async_gateway_idle_without_probe():
    pool = InstancePool()
    inst = pool.add_instance(url="http://unreachable.invalid", name="gw",
                             protocol="async_gateway", api_key="sk", model="M")
    pool.set_status(inst.id, InstanceStatus.OFFLINE)
    await pool.health_check(timeout=1)
    # 不发探测请求，直接视为可用
    assert pool.get_instance(inst.id).status == InstanceStatus.IDLE
