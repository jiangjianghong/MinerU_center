"""Tests for MinerUAsyncProtocol (/tasks -> poll -> /result) and streaming upload/download."""

import json
from pathlib import Path

import httpx
import pytest

from app.models.instance import MinerUInstance
from app.services import task_store
from app.services.upstream.common import NonRetryableUpstreamError, UpstreamResult
from app.services.upstream.mineru_async import MinerUAsyncProtocol


async def _noop_sleep(*args, **kwargs):
    return None


@pytest.fixture(autouse=True)
def _isolate_tasks_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(task_store, "TASKS_DIR", str(tmp_path / "tasks"))
    monkeypatch.setattr("asyncio.sleep", _noop_sleep)


def _inst(**kwargs):
    kwargs.setdefault("protocol", "mineru_async")
    kwargs.setdefault("backend", "auto")
    kwargs.setdefault("poll_interval", 2)
    return MinerUInstance(name="m3", url="http://10.0.0.8:8000", **kwargs)


async def test_mineru_async_disk_multifile_lang_list_and_envelope_strip():
    up_dir = Path(task_store.TASKS_DIR) / "t-1" / "uploads"
    up_dir.mkdir(parents=True, exist_ok=True)
    f1 = up_dir / "dup.pdf"
    f2 = up_dir / "dup__upload_2.pdf"
    f1.write_bytes(b"%PDF-1")
    f2.write_bytes(b"%PDF-2")

    captured = {}
    updates = []

    async def on_update(**kw):
        updates.append(kw)

    poll_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        if request.method == "POST" and request.url.path == "/tasks":
            captured["submit_body"] = request.content
            return httpx.Response(
                202,
                json={
                    "task_id": "up-123",
                    "status": "pending",
                    "backend": "hybrid-engine",
                    "file_names": ["dup", "dup_2"],
                    # Upstream returns localhost; pin_host must rewrite to 10.0.0.8:8000
                    "status_url": "http://127.0.0.1:8000/tasks/up-123",
                    "result_url": "http://127.0.0.1:8000/tasks/up-123/result",
                },
            )
        if request.method == "GET" and request.url.path == "/tasks/up-123":
            assert request.url.netloc == b"10.0.0.8:8000"
            poll_count += 1
            status = "processing" if poll_count == 1 else "completed"
            return httpx.Response(200, json={"task_id": "up-123", "status": status, "backend": "hybrid-engine"})
        if request.method == "GET" and request.url.path == "/tasks/up-123/result":
            assert request.url.netloc == b"10.0.0.8:8000"
            # Simulate result payload that happens to include upstream envelope keys
            return httpx.Response(
                200,
                json={
                    "task_id": "up-123",
                    "status_url": "http://127.0.0.1:8000/tasks/up-123",
                    "backend": "hybrid-engine",
                    "version": "3.4.5",
                    "results": {"dup": {"md_content": "# 1"}, "dup_2": {"md_content": "# 2"}},
                },
            )
        return httpx.Response(404)

    payload = {
        "uploads": [
            {"original_name": "dup.pdf", "stem": "dup", "path": "t-1/uploads/dup.pdf", "content_type": "application/pdf"},
            {"original_name": "dup.pdf", "stem": "dup_2", "path": "t-1/uploads/dup__upload_2.pdf", "content_type": "application/pdf"},
        ],
        "lang_list": ["ch", "en"],
        "backend": "auto",
        "return_md": True,
    }
    proto = MinerUAsyncProtocol(transport=httpx.MockTransport(handler))
    res = await proto.execute(_inst(), payload, timeout=30, task_id="t-1", on_update=on_update)

    assert isinstance(res, UpstreamResult)
    assert res.upstream_task_id == "up-123"
    assert res.backend == "hybrid-engine"
    assert res.version == "3.4.5"
    assert res.file_names == ["dup", "dup_2"]
    assert updates[0]["upstream_task_id"] == "up-123"

    # Backend must be omitted when both request and instance are "auto"
    assert b'name="backend"' not in captured["submit_body"]
    assert captured["submit_body"].count(b'name="files"') == 2
    assert captured["submit_body"].count(b'name="lang_list"') == 2
    assert captured["submit_body"].count(b'filename="dup.pdf"') == 2

    saved = json.loads(task_store.resolve_path(res.result_path).read_text(encoding="utf-8"))
    assert saved == {
        "backend": "hybrid-engine",
        "version": "3.4.5",
        "results": {"dup": {"md_content": "# 1"}, "dup_2": {"md_content": "# 2"}},
    }


async def test_mineru_async_fast_path_zip_and_backend_precedence():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            captured["body"] = request.content
            return httpx.Response(202, json={"task_id": "z1", "status": "completed"})
        if request.method == "GET" and request.url.path == "/tasks/z1/result":
            return httpx.Response(
                200,
                content=b"PK\x03\x04ZIPCONTENT",
                headers={"content-type": "application/zip"},
            )
        return httpx.Response(404)

    proto = MinerUAsyncProtocol(transport=httpx.MockTransport(handler))
    res = await proto.execute(
        _inst(backend="pipeline"),
        {"file_name": "a.pdf", "file_base64": "JVBERg==", "backend": "vlm-engine", "response_format_zip": True},
        timeout=30,
        task_id="t-zip",
    )
    assert b'vlm-engine' in captured["body"]
    assert isinstance(res, UpstreamResult)
    assert res.content_type == "application/zip"
    assert task_store.resolve_path(res.result_path).read_bytes() == b"PK\x03\x04ZIPCONTENT"


async def test_mineru_async_poll_transient_errors_202_retry_and_404_non_retryable():
    polls = 0
    results = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal polls, results
        if request.method == "POST":
            return httpx.Response(202, json={"task_id": "p1", "status": "pending"})
        if request.method == "GET" and request.url.path == "/tasks/p1":
            polls += 1
            if polls <= 2:
                return httpx.Response(503, text="busy")
            return httpx.Response(200, json={"task_id": "p1", "status": "completed"})
        if request.method == "GET" and request.url.path == "/tasks/p1/result":
            results += 1
            if results == 1:
                return httpx.Response(202, json={"status": "processing"})
            return httpx.Response(
                200,
                json={"backend": "pipeline", "version": "3.4.5", "results": {"a": {"md_content": "ok"}}},
            )
        return httpx.Response(404)

    proto = MinerUAsyncProtocol(transport=httpx.MockTransport(handler))
    res = await proto.execute(_inst(backend="pipeline"), {"file_name": "a.pdf", "file_base64": ""}, timeout=30, task_id="t-ok")
    assert polls == 3
    assert results == 2
    assert res.backend == "pipeline"

    # 404/405 on POST /tasks -> NonRetryableUpstreamError
    def no_async_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"detail": "Not Found"})

    proto_404 = MinerUAsyncProtocol(transport=httpx.MockTransport(no_async_handler))
    with pytest.raises(NonRetryableUpstreamError):
        await proto_404.execute(_inst(), {"file_name": "a.pdf", "file_base64": ""}, timeout=30, task_id="t-404")

    # 409 on /result -> RuntimeError
    def fail_409_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"task_id": "f1", "status": "completed"})
        return httpx.Response(409, json={"error": "parse crashed"})

    proto_409 = MinerUAsyncProtocol(transport=httpx.MockTransport(fail_409_handler))
    with pytest.raises(RuntimeError, match="parse crashed"):
        await proto_409.execute(_inst(), {"file_name": "a.pdf", "file_base64": ""}, timeout=30, task_id="t-409")


async def test_mineru_async_health_check_fallback_openapi():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(404)
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json={})
        return httpx.Response(500)

    proto = MinerUAsyncProtocol(transport=httpx.MockTransport(handler))
    assert await proto.health_check(_inst(), timeout=5) is True
