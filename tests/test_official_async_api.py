"""Tests for MinerU 3.x official async API compatibility (/tasks, /file_parse, /health)."""

import gzip
import json
from pathlib import Path

import httpx
from httpx import ASGITransport
import pytest

from app import main
from app.models.config import CenterConfig
from app.models.task import Task, TaskStatus
from app.services import database, task_store
from app.services.instance_pool import InstancePool
from app.services.queue_manager import QueueManager
from app.services.scheduler import Scheduler


@pytest.fixture
async def isolated_app(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "api.db"))
    monkeypatch.setattr(task_store, "TASKS_DIR", str(tmp_path / "tasks"))
    await database.init_database()

    cfg = CenterConfig()
    queue = QueueManager()
    pool = InstancePool()
    sched = Scheduler(queue, pool, cfg)

    monkeypatch.setattr(main, "config", cfg)
    monkeypatch.setattr(main, "queue_manager", queue)
    monkeypatch.setattr(main, "instance_pool", pool)
    monkeypatch.setattr(main, "scheduler", sched)
    monkeypatch.setattr(main, "inflight_uploads", 0)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=main.app), base_url="http://test"
    ) as client:
        yield client, queue, pool, sched, cfg, tmp_path


async def test_post_tasks_returns_202_exact_keys_and_multi_file_dedup(isolated_app):
    client, queue, _, _, _, _ = isolated_app
    resp = await client.post(
        "/tasks",
        files=[
            ("files", ("doc.pdf", b"%PDF-1.4 A", "application/pdf")),
            ("files", ("doc.pdf", b"%PDF-1.4 B", "application/pdf")),
        ],
        data={"lang_list": ["ch", "en"]},
    )
    assert resp.status_code == 202
    body = resp.json()
    expected_keys = {
        "task_id", "status", "backend", "file_names", "created_at",
        "started_at", "completed_at", "error", "status_url", "result_url",
        "queued_ahead", "message",
    }
    assert set(body.keys()) == expected_keys
    assert body["status"] == "pending"
    assert body["backend"] == "auto"
    assert body["file_names"] == ["doc", "doc_2"]
    assert body["queued_ahead"] == 0
    assert body["message"] == "Task submitted successfully"
    assert body["created_at"].endswith("+00:00")
    assert body["status_url"] == f"http://test/tasks/{body['task_id']}"
    assert body["result_url"] == f"http://test/tasks/{body['task_id']}/result"

    queued = queue.get(body["task_id"])
    assert queued is not None
    assert queued.payload["lang_list"] == ["ch", "en"]
    assert len(queued.payload["uploads"]) == 2
    assert task_store.uploads_exist(queued.payload["uploads"])


async def test_post_tasks_client_side_and_return_original_file_flags(isolated_app):
    client, queue, _, _, _, _ = isolated_app
    r1 = await client.post(
        "/tasks",
        files=[("files", ("a.pdf", b"PDF", "application/pdf"))],
        data={
            "client_side_output_generation": "true",
            "return_md": "true",
            "return_middle_json": "false",
            "return_original_file": "true",
            "response_format_zip": "false",
        },
    )
    assert r1.status_code == 202
    t1 = queue.get(r1.json()["task_id"])
    assert t1.payload["return_md"] is False
    assert t1.payload["return_middle_json"] is True
    assert t1.payload["return_model_output"] is True
    assert t1.payload["return_content_list"] is False
    assert t1.payload["return_images"] is True
    assert t1.payload["return_original_file"] is False


async def test_post_tasks_validation_and_limits(isolated_app, monkeypatch):
    client, queue, _, _, cfg, _ = isolated_app

    bad_pm = await client.post(
        "/tasks",
        files=[("files", ("a.pdf", b"PDF", "application/pdf"))],
        data={"parse_method": "bad"},
    )
    assert bad_pm.status_code == 400

    monkeypatch.setattr(cfg, "max_upload_bytes", 3)
    too_big = await client.post(
        "/tasks",
        files=[("files", ("a.pdf", b"1234", "application/pdf"))],
    )
    assert too_big.status_code == 413

    monkeypatch.setattr(cfg, "max_upload_bytes", 1024 * 1024)
    cfg.max_queue_size = 10
    blank_lang = await client.post(
        "/tasks",
        files=[("files", ("lang.pdf", b"123", "application/pdf"))],
        data={"lang_list": ""},
    )
    assert blank_lang.status_code == 202
    assert queue.get(blank_lang.json()["task_id"]).payload["lang_list"] == ["ch"]
    queue.remove(blank_lang.json()["task_id"])

    cfg.max_queue_size = 1
    ok = await client.post(
        "/tasks",
        files=[("files", ("a.pdf", b"123", "application/pdf"))],
    )
    assert ok.status_code == 202
    full = await client.post(
        "/tasks",
        files=[("files", ("b.pdf", b"123", "application/pdf"))],
    )
    assert full.status_code == 429


async def test_get_task_status_queued_ahead_priority_and_expired_404(isolated_app):
    client, queue, _, _, _, _ = isolated_app
    t_low = Task(priority=2, payload={"file_name": "low.pdf"}, file_names=["low"])
    t_high = Task(priority=9, payload={"file_name": "high.pdf"}, file_names=["high"])
    queue.enqueue(t_low)
    queue.enqueue(t_high)
    await database.save_task(
        t_low.id, "pending", 2, {}, "low.pdf", "2026-12-18T00:00:00Z", file_names=["low"]
    )
    await database.save_task(
        t_high.id, "pending", 9, {}, "high.pdf", "2026-12-18T00:00:00Z", file_names=["high"]
    )

    r_high = await client.get(f"/tasks/{t_high.id}")
    r_low = await client.get(f"/tasks/{t_low.id}")
    assert r_high.status_code == 200
    assert r_low.status_code == 200
    assert set(r_high.json().keys()) == {
        "task_id", "status", "backend", "file_names", "created_at",
        "started_at", "completed_at", "error", "status_url", "result_url",
        "queued_ahead",
    }
    assert r_high.json()["queued_ahead"] == 0
    assert r_low.json()["queued_ahead"] == 1

    # Expired DB task returns 404
    await database.save_task(
        "exp-1", "completed", 5, {}, "x.pdf", "2026-12-18T00:00:00Z", file_names=["x"]
    )
    await database.update_task_status("exp-1", "completed", result_expired=True)
    assert (await client.get("/tasks/exp-1")).status_code == 404
    assert (await client.get("/tasks/exp-1/result")).status_code == 404


async def test_get_task_result_states_json_and_zip(isolated_app, tmp_path):
    client, queue, _, _, _, _ = isolated_app

    # Pending -> 202 without queued_ahead
    t_pending = Task(payload={"file_name": "p.pdf"}, file_names=["p"])
    queue.enqueue(t_pending)
    r_pend = await client.get(f"/tasks/{t_pending.id}/result")
    assert r_pend.status_code == 202
    assert "queued_ahead" not in r_pend.json()
    assert r_pend.json()["message"] == "Task result is not ready yet"

    # Failed -> 409 without queued_ahead
    await database.save_task(
        "fail-1", "failed", 5, {}, "f.pdf", "2026-12-18T00:00:00Z",
        error="boom", file_names=["f"],
    )
    r_fail = await client.get("/tasks/fail-1/result")
    assert r_fail.status_code == 409
    assert r_fail.json()["status"] == "failed"
    assert r_fail.json()["error"] == "boom"
    assert "queued_ahead" not in r_fail.json()

    # Completed JSON from disk -> bare {backend, version, results}, no task_id/status_url
    t_dir = Path(task_store.TASKS_DIR) / "done-json"
    t_dir.mkdir(parents=True, exist_ok=True)
    (t_dir / "result.json").write_text(
        json.dumps({"backend": "hybrid-engine", "version": "3.4.5", "results": {"a": {"md_content": "# Hi"}}}),
        encoding="utf-8",
    )
    await database.save_task(
        "done-json", "completed", 5, {}, "a.pdf", "2026-12-18T00:00:00Z",
        backend="hybrid-engine", file_names=["a"],
    )
    await database.update_task_status(
        "done-json", "completed",
        result_path="done-json/result.json",
        result_content_type="application/json",
    )
    r_json = await client.get("/tasks/done-json/result")
    assert r_json.status_code == 200
    assert r_json.json() == {
        "backend": "hybrid-engine",
        "version": "3.4.5",
        "results": {"a": {"md_content": "# Hi"}},
    }
    assert "task_id" not in r_json.json()

    # Completed ZIP -> application/zip and NOT gzip-compressed by middleware
    z_dir = Path(task_store.TASKS_DIR) / "done-zip"
    z_dir.mkdir(parents=True, exist_ok=True)
    zip_bytes = b"PK\x03\x04" + b"A" * 2048
    (z_dir / "result.zip").write_bytes(zip_bytes)
    await database.save_task(
        "done-zip", "completed", 5, {}, "a.pdf", "2026-12-18T00:00:00Z",
        backend="hybrid-engine", file_names=["a"], response_format_zip=True,
    )
    await database.update_task_status(
        "done-zip", "completed",
        result_path="done-zip/result.zip",
        result_content_type="application/zip",
    )
    r_zip = await client.get("/tasks/done-zip/result", headers={"Accept-Encoding": "gzip"})
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"].startswith("application/zip")
    assert "content-encoding" not in r_zip.headers
    assert "done-zip.zip" in r_zip.headers.get("content-disposition", "")
    assert r_zip.content == zip_bytes


async def test_sync_file_parse_json_zip_failure_and_legacy_async(isolated_app, monkeypatch):
    client, _, _, sched, _, _ = isolated_app

    # 1. Sync JSON success from disk (stream_merged_json_result, no duplicate backend key)
    async def wait_json(task_id):
        t_dir = Path(task_store.TASKS_DIR) / task_id
        t_dir.mkdir(parents=True, exist_ok=True)
        (t_dir / "result.json").write_text(
            json.dumps({
                "backend": "vlm-engine",
                "version": "3.4.5",
                "results": {"doc": {"md_content": "# Title " + ("X" * 1500)}},
            }),
            encoding="utf-8",
        )
        t = Task(id=task_id, payload={"file_name": "doc.pdf"}, file_names=["doc"], backend="vlm-engine")
        t.status = TaskStatus.COMPLETED
        t.result_path = f"{task_id}/result.json"
        t.result_content_type = "application/json"
        t.result_has_backend = True
        return t

    monkeypatch.setattr(sched, "wait_for_task", wait_json)
    r_sync_json = await client.post(
        "/file_parse",
        files=[("files", ("doc.pdf", b"%PDF", "application/pdf"))],
        headers={"Accept-Encoding": "gzip"},
    )
    assert r_sync_json.status_code == 200
    body = r_sync_json.json()
    assert body["status"] == "completed"
    assert body["backend"] == "vlm-engine"
    assert body["version"] == "3.4.5"
    assert body["results"]["doc"]["md_content"].startswith("# Title ")
    assert r_sync_json.text.count('"backend"') == 1

    # 2. Sync ZIP success -> headers attached
    async def wait_zip(task_id):
        t_dir = Path(task_store.TASKS_DIR) / task_id
        t_dir.mkdir(parents=True, exist_ok=True)
        (t_dir / "result.zip").write_bytes(b"PK\x03\x04ZIPDATA")
        t = Task(
            id=task_id,
            payload={"file_name": "doc.pdf"},
            file_names=["doc"],
            backend="hybrid-engine",
            response_format_zip=True,
        )
        t.status = TaskStatus.COMPLETED
        t.result_path = f"{task_id}/result.zip"
        t.result_content_type = "application/zip"
        return t

    monkeypatch.setattr(sched, "wait_for_task", wait_zip)
    r_sync_zip = await client.post(
        "/file_parse",
        files=[("files", ("doc.pdf", b"%PDF", "application/pdf"))],
        data={"response_format_zip": "true"},
    )
    assert r_sync_zip.status_code == 200
    assert r_sync_zip.content == b"PK\x03\x04ZIPDATA"
    tid_zip = r_sync_zip.headers["x-mineru-task-id"]
    assert r_sync_zip.headers["x-mineru-task-status"] == "completed"
    assert r_sync_zip.headers["x-mineru-task-status-url"].endswith(f"/tasks/{tid_zip}")
    assert r_sync_zip.headers["x-mineru-task-result-url"].endswith(f"/tasks/{tid_zip}/result")

    # 3. Sync failure -> 409
    async def wait_fail(task_id):
        t = Task(id=task_id, file_names=["doc"], error="upstream boom")
        t.status = TaskStatus.FAILED
        return t

    monkeypatch.setattr(sched, "wait_for_task", wait_fail)
    r_fail = await client.post(
        "/file_parse",
        files=[("files", ("doc.pdf", b"%PDF", "application/pdf"))],
    )
    assert r_fail.status_code == 409
    assert r_fail.json()["message"] == "Task execution failed"

    # 4. Sync aborted -> 503
    async def wait_none(task_id):
        return None

    monkeypatch.setattr(sched, "wait_for_task", wait_none)
    r_503 = await client.post(
        "/file_parse",
        files=[("files", ("doc.pdf", b"%PDF", "application/pdf"))],
    )
    assert r_503.status_code == 503

    # 5. /file_parse has no official async parameter; remains synchronous even if async=true sent
    schema_resp = await client.get("/openapi.json")
    assert schema_resp.status_code == 200
    fp_schema = schema_resp.json()["paths"]["/file_parse"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert "async" not in fp_schema.get("properties", {})

    r_legacy_async = await client.post(
        "/file_parse",
        files=[("files", ("doc.pdf", b"%PDF", "application/pdf"))],
        data={"async": "true"},
    )
    assert r_legacy_async.status_code == 503


async def test_health_endpoint_200_and_503(isolated_app, monkeypatch):
    client, _, pool, sched, _, _ = isolated_app
    inst = pool.add_instance("http://node1", "n1", max_concurrency=4)
    assert inst.enabled

    monkeypatch.setattr(sched, "is_healthy", lambda: False)
    r_bad = await client.get("/health")
    assert r_bad.status_code == 503
    assert r_bad.json()["status"] == "unhealthy"

    monkeypatch.setattr(sched, "is_healthy", lambda: True)
    r_ok = await client.get("/health")
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["status"] == "healthy"
    assert body["protocol_version"] == 2
    assert body["processing_window_size"] == 64
    assert body["max_concurrent_requests"] == 4


async def test_api_tasks_get_falls_back_to_db_with_disk_result(isolated_app):
    client, _, _, _, _, _ = isolated_app
    t_dir = Path(task_store.TASKS_DIR) / "api-done"
    t_dir.mkdir(parents=True, exist_ok=True)
    (t_dir / "result.json").write_text(
        json.dumps({"backend": "pipeline", "version": "3.4.5", "results": {"a": {"md_content": "# DB"}}}),
        encoding="utf-8",
    )
    await database.save_task(
        "api-done", "completed", 5, {}, "a.pdf", "2026-12-18T00:00:00Z",
        backend="pipeline", file_names=["a"],
    )
    await database.update_task_status(
        "api-done", "completed",
        result_path="api-done/result.json",
        result_content_type="application/json",
    )

    r = await client.get("/api/tasks/api-done")
    assert r.status_code == 200
    body = r.json()
    assert body["task_id"] == "api-done"
    assert body["status"] == "completed"
    assert body["result"]["results"]["a"]["md_content"] == "# DB"


async def test_config_hot_update_retention_upload_and_manual_cleanup(isolated_app, monkeypatch):
    client, _, _, sched, _, _ = isolated_app
    monkeypatch.setattr(sched, "is_healthy", lambda: True)

    bad = await client.patch("/api/config", json={"max_upload_bytes": -1})
    assert bad.status_code == 422

    r_upd = await client.patch(
        "/api/config",
        json={
            "max_upload_bytes": 2048,
            "task_retention_seconds": 7200,
            "task_cleanup_interval_seconds": 120,
        },
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["max_upload_bytes"] == 2048

    health = (await client.get("/health")).json()
    assert health["task_retention_seconds"] == 7200
    assert health["task_cleanup_interval_seconds"] == 120

    r_clean = await client.post("/api/tasks/cleanup")
    assert r_clean.status_code == 200
    assert r_clean.json() == {"cleaned": 0}
