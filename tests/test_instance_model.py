# tests/test_instance_model.py
from app.models.instance import MinerUInstance, InstanceCreate, InstanceResponse


def test_instance_defaults_to_mineru_async_protocol():
    inst = MinerUInstance(name="n", url="http://x")
    assert inst.protocol == "mineru_async"
    assert inst.backend == "auto"
    assert inst.api_key is None
    assert inst.model is None
    assert inst.poll_interval == 3


def test_instance_create_accepts_async_gateway_fields():
    c = InstanceCreate(name="n", url="http://x", protocol="async_gateway",
                       api_key="sk-1", model="Mineru-3.4.5-SS", poll_interval=5)
    assert c.protocol == "async_gateway"
    assert c.api_key == "sk-1"
    assert c.model == "Mineru-3.4.5-SS"
    assert c.poll_interval == 5


def test_instance_response_exposes_protocol_fields():
    fields = InstanceResponse.model_fields
    assert {"protocol", "api_key", "model", "poll_interval"} <= set(fields)
