# tests/test_upstream_async_gateway.py
import base64
import httpx
import pytest
from app.models.instance import MinerUInstance
from app.services.upstream.async_gateway import AsyncGatewayProtocol, build_gateway_form


def _instance(**kw):
    kw.setdefault("protocol", "async_gateway")
    kw.setdefault("api_key", "sk-1")
    kw.setdefault("model", "Mineru-3.4.5-SS")
    kw.setdefault("poll_interval", 1)
    return MinerUInstance(name="gw", url="http://gw", **kw)


def _payload():
    return {"file_name": "sample.pdf",
            "file_base64": base64.b64encode(b"PDF").decode(),
            "backend": "auto", "return_md": "true", "return_middle_json": "false",
            "lang_list": "ch", "start_page_id": "0"}


def test_build_form_maps_fields_and_bools():
    files, data = build_gateway_form(_payload(), _instance(backend="hybrid-engine"))
    assert files[0][0] == "files"
    assert data["model"] == "Mineru-3.4.5-SS"
    assert data["backend"] == "hybrid-engine"       # auto -> 实例 backend
    assert data["return_md"] is True                # "true" -> bool
    assert data["return_middle_json"] is False
    assert data["lang_list"] == "ch"


def test_build_form_omits_backend_when_both_auto():
    _, data = build_gateway_form(_payload(), _instance(backend="auto"))
    assert "backend" not in data


async def test_execute_submit_poll_result_happy_path(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _noop_sleep)
    calls = {"status": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        assert request.headers["authorization"] == "Bearer sk-1"
        if request.method == "POST" and p == "/v1/doc/tasks":
            return httpx.Response(200, json={
                "task_id": "task_x", "status": "pending",
                "status_url": "http://gw/v1/doc/tasks/task_x",
                "result_url": "http://gw/v1/doc/tasks/task_x/result"})
        if request.method == "GET" and p == "/v1/doc/tasks/task_x":
            calls["status"] += 1
            status = "processing" if calls["status"] == 1 else "completed"
            return httpx.Response(200, json={"task_id": "task_x", "status": status, "error": None})
        if request.method == "GET" and p == "/v1/doc/tasks/task_x/result":
            return httpx.Response(200, json={"backend": "hybrid-engine", "version": "3.4.5",
                                             "results": {"sample": {"md_content": "# ok"}}})
        return httpx.Response(404)

    proto = AsyncGatewayProtocol(transport=httpx.MockTransport(handler))
    result = await proto.execute(_instance(), _payload(), timeout=30)
    assert result["results"]["sample"]["md_content"] == "# ok"
    assert calls["status"] == 2  # processing 后再 completed


async def test_execute_raises_on_failed_status(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _noop_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": "t", "status": "pending",
                                             "status_url": "http://gw/v1/doc/tasks/t",
                                             "result_url": "http://gw/v1/doc/tasks/t/result"})
        return httpx.Response(200, json={"task_id": "t", "status": "failed", "error": "boom"})

    proto = AsyncGatewayProtocol(transport=httpx.MockTransport(handler))
    with pytest.raises(RuntimeError, match="boom"):
        await proto.execute(_instance(), _payload(), timeout=30)


async def _noop_sleep(*a, **k):
    return None
