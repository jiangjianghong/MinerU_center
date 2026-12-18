import base64
from functools import partial

import httpx
import pytest
from fastapi import FastAPI

from app.api.instances import get_instance_pool, router
from app.services import database
from app.services.instance_pool import InstancePool
from app.services.mineru_client import MinerUClient


@pytest.fixture
def instance_api(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "instances.db"))
    pool = InstancePool()
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_instance_pool] = lambda: pool
    return app, pool


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [
    "pipeline", "vllm-async-engine", "vlm-engine", "My Custom/后端:v2",
])
async def test_backend_create_update_persist_and_reload(instance_api, backend):
    app, pool = instance_api
    await database.init_database()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/instances", json={
            "name": "test", "url": "http://mineru", "backend": f"  {backend}  ",
        })
        assert response.status_code == 200, response.text
        created = response.json()
        assert created["backend"] == backend
        assert pool.get_instance(created["id"]).backend == backend
        listed = await client.get("/api/instances")
        assert listed.json()[0]["backend"] == backend

        updated = await client.patch(f"/api/instances/{created['id']}", json={"backend": " updated/自定义 "})
        assert updated.status_code == 200, updated.text
        assert updated.json()["backend"] == "updated/自定义"
        saved = (await database.load_instances())[0]
        restored = InstancePool().add_instance(saved["url"], saved["name"], saved["backend"])
        assert restored.backend == "updated/自定义"


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["", " \t\n "])
async def test_empty_backend_is_rejected_without_changing_instance(instance_api, backend):
    app, pool = instance_api
    await database.init_database()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        invalid = await client.post("/api/instances", json={"name": "test", "url": "http://mineru", "backend": backend})
        assert invalid.status_code == 422
        assert pool.get_all() == []
        created = (await client.post("/api/instances", json={"name": "test", "url": "http://mineru"})).json()
        assert created["backend"] == "auto"
        invalid_edit = await client.patch(f"/api/instances/{created['id']}", json={"name": "changed", "backend": backend})
        assert invalid_edit.status_code == 422
        assert pool.get_instance(created["id"]).name == "test"
        assert (await database.load_instances())[0]["backend"] == "auto"


@pytest.mark.asyncio
async def test_partial_edit_preserves_custom_backend(instance_api):
    app, pool = instance_api
    await database.init_database()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/api/instances", json={"name": "test", "url": "http://mineru", "backend": "custom"})
        assert created.status_code == 200, created.text
        instance_id = created.json()["id"]
        for patch in ({"name": "new name"}, {"backend": None}):
            response = await client.patch(f"/api/instances/{instance_id}", json=patch)
            assert response.status_code == 200
            assert response.json()["backend"] == "custom"
        assert pool.get_instance(instance_id).backend == "custom"


@pytest.mark.asyncio
@pytest.mark.parametrize("task_backend, expected", [(None, "custom-engine"), ("auto", "custom-engine"), ("pipeline", "pipeline")])
async def test_mineru_receives_resolved_backend(monkeypatch, task_backend, expected):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    payload = {"file_base64": base64.b64encode(b"pdf").decode(), "file_name": "test.pdf"}
    if task_backend is not None:
        payload["backend"] = task_backend
    assert await MinerUClient("http://mineru").submit_task(payload, "custom-engine") == {"ok": True}
    assert f'name="backend"\r\n\r\n{expected}\r\n'.encode() in requests[0].content


@pytest.mark.asyncio
async def test_mineru_omits_backend_when_both_auto(monkeypatch):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    monkeypatch.setattr(httpx, "AsyncClient", partial(httpx.AsyncClient, transport=httpx.MockTransport(respond)))
    payload = {"file_base64": base64.b64encode(b"pdf").decode(), "file_name": "test.pdf", "backend": "auto"}
    assert await MinerUClient("http://mineru").submit_task(payload, "auto") == {"ok": True}
    assert b'name="backend"' not in requests[0].content
