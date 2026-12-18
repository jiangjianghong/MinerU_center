import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import Annotated, Any
import uuid

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .api import config_router, debug_router, instances_router, stats_router, tasks_router
from .config import settings
from .models.config import CenterConfig
from .models.instance import InstanceStatus
from .models.task import Task, TaskStatus
from .services import database, task_store
from .services.instance_pool import InstancePool
from .services.queue_manager import QueueManager
from .services.scheduler import Scheduler
from .services.upstream import close_shared_client
from .utils.official_api import (
    API_PROTOCOL_VERSION,
    DEFAULT_PROCESSING_WINDOW_SIZE,
    ParseRequestOptions,
    SmartGZipMiddleware,
    build_completed_result_response,
    build_non_completed_result_response,
    map_wire_status,
    parse_request_form,
    to_official_status_payload,
)
from .utils.request_source import get_client_ip
from .utils.time import to_utc_iso

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)

# Global instances
config = CenterConfig()
queue_manager = QueueManager()
instance_pool = InstancePool()
scheduler = Scheduler(queue_manager, instance_pool, config)
inflight_uploads: int = 0

# Health check task
health_check_task: asyncio.Task | None = None


def set_global_config(new_config: CenterConfig) -> None:
    """Update global config."""
    global config
    config = new_config
    scheduler.config = new_config


async def save_config_to_db(new_config: CenterConfig) -> None:
    """Save config to database."""
    await database.save_config(new_config)


async def health_check_loop():
    """Periodic health check loop."""
    while True:
        try:
            await instance_pool.health_check(config.instance_timeout)
            await asyncio.sleep(config.health_check_interval)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error(f"Health check error: {e}")
            await asyncio.sleep(5)


async def load_persisted_data():
    """Load persisted configuration and instances from database."""
    global config

    await database.init_database()
    legacy_urls = await database.clear_legacy_request_urls()
    if legacy_urls:
        logger.warning("Cleared %s legacy backend request URLs", legacy_urls)

    active_ids = await database.get_active_task_ids()
    interrupted = await database.fail_interrupted_tasks(
        "Service restarted before task completion"
    )
    if interrupted:
        logger.warning("Marked %s interrupted tasks as failed", interrupted)
    for task_id in active_ids:
        await asyncio.to_thread(task_store.cleanup_uploads, task_id)

    config = await database.load_config()
    scheduler.config = config
    logger.info(f"Loaded config from database: task_timeout={config.task_timeout}s")

    instances = await database.load_instances()
    for inst_data in instances:
        instance = instance_pool.add_instance(
            inst_data["url"],
            inst_data["name"],
            backend=inst_data.get("backend", "auto"),
            protocol=inst_data.get("protocol", "mineru_async"),
            api_key=inst_data.get("api_key"),
            model=inst_data.get("model"),
            poll_interval=inst_data.get("poll_interval", 3),
            max_concurrency=inst_data.get("max_concurrency", 1),
            schedule_priority=inst_data.get("schedule_priority", 0),
        )
        instance_pool._instances.pop(instance.id)
        instance.id = inst_data["id"]
        instance.enabled = inst_data["enabled"]
        instance.total_tasks = inst_data["total_tasks"]
        instance.failed_tasks = inst_data["failed_tasks"]
        instance.status = InstanceStatus.IDLE if instance.enabled else InstanceStatus.DISABLED
        instance_pool._instances[instance.id] = instance

    logger.info(f"Loaded {len(instances)} instances from database")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    global health_check_task

    logger.info("Starting MinerU Center...")
    await load_persisted_data()
    await scheduler.start()
    health_check_task = asyncio.create_task(health_check_loop())
    logger.info("MinerU Center started successfully")

    yield

    logger.info("Shutting down MinerU Center...")
    await scheduler.stop()
    if health_check_task:
        health_check_task.cancel()
        try:
            await health_check_task
        except asyncio.CancelledError:
            pass
    await close_shared_client()
    logger.info("MinerU Center shut down successfully")


app = FastAPI(
    title="MinerU Center",
    description="Unified management center for multiple MinerU instances",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(SmartGZipMiddleware, minimum_size=1000, compresslevel=5)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(tasks_router)
app.include_router(instances_router)
app.include_router(config_router)
app.include_router(stats_router)
app.include_router(debug_router)


def _task_to_record(task: Task) -> dict[str, Any]:
    raw = task.result or {}
    file_names = list(task.file_names or [])
    if not file_names and isinstance(raw.get("results"), dict) and raw["results"]:
        file_names = list(raw["results"].keys())
    if not file_names and task.payload and task.payload.get("file_name"):
        file_names = [os.path.splitext(task.payload["file_name"])[0]]

    backend = (
        raw.get("backend")
        or task.backend
        or (task.payload or {}).get("backend")
        or "auto"
    )
    return {
        "task_id": task.id,
        "status": map_wire_status(task.status),
        "backend": backend,
        "version": task.version or raw.get("version"),
        "file_names": file_names,
        "created_at": task.created_at,
        "started_at": task.started_at,
        "completed_at": task.completed_at,
        "error": task.error,
        "result_path": task.result_path,
        "result_content_type": task.result_content_type,
        "result_size": task.result_size,
        "response_format_zip": task.response_format_zip,
        "result_has_backend": task.result_has_backend,
        "result": task.result,
    }


def _row_to_record(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("result") or {}
    file_names = list(row.get("file_names") or [])
    if not file_names and isinstance(raw.get("results"), dict) and raw["results"]:
        file_names = list(raw["results"].keys())
    if not file_names and row.get("file_name"):
        file_names = [os.path.splitext(row["file_name"])[0]]

    return {
        "task_id": row["id"],
        "status": map_wire_status(row.get("status")),
        "backend": row.get("backend") or raw.get("backend") or "auto",
        "version": row.get("version") or raw.get("version"),
        "file_names": file_names,
        "created_at": row.get("created_at"),
        "started_at": row.get("started_at"),
        "completed_at": row.get("completed_at"),
        "error": row.get("error"),
        "result_path": row.get("result_path"),
        "result_content_type": row.get("result_content_type"),
        "result_size": row.get("result_size"),
        "response_format_zip": bool(row.get("response_format_zip")),
        "result_has_backend": True,
        "result": row.get("result"),
    }


async def _resolve_task_record(
    task_id: str,
    *,
    include_result: bool = False,
) -> dict[str, Any] | None:
    task = queue_manager.get(task_id) or scheduler.get_running_task(task_id)
    if task is not None:
        return _task_to_record(task)

    row = await database.get_task(task_id, include_result=include_result)
    if row is None or row.get("result_expired"):
        return None
    return _row_to_record(row)


async def _admit_and_submit_official(
    request: Request,
    options: ParseRequestOptions,
    *,
    is_async: bool,
) -> Task:
    global inflight_uploads
    if queue_manager.size() + inflight_uploads >= config.max_queue_size:
        await task_store.close_upload_files(options.files)
        raise HTTPException(status_code=429, detail="Queue is full")

    task_id = str(uuid.uuid4())
    inflight_uploads += 1
    try:
        uploads = await task_store.save_upload_files(
            task_id, options.files, max_bytes=settings.max_upload_bytes
        )
    finally:
        inflight_uploads = max(0, inflight_uploads - 1)

    payload = options.to_payload(uploads)
    file_names = [item["stem"] for item in uploads]
    client_ip = get_client_ip(request)
    task = Task(
        id=task_id,
        payload=payload,
        request_url=client_ip,
        backend=options.backend,
        file_names=file_names,
        is_async=is_async,
        response_format_zip=options.response_format_zip,
    )

    try:
        await database.save_task(
            task_id=task.id,
            status=task.status.value,
            priority=task.priority,
            payload=payload,
            file_name=payload["file_name"],
            created_at=to_utc_iso(task.created_at),
            request_url=client_ip,
            backend=task.backend,
            file_names=file_names,
            is_async=is_async,
            response_format_zip=options.response_format_zip,
        )
    except Exception as e:
        logger.error(f"Failed to save task to database: {e}")

    if not is_async:
        scheduler.pre_register_task_future(task.id)

    queue_manager.enqueue(task)
    scheduler.notify_wakeup()
    return task


@app.post("/tasks", status_code=202)
async def submit_parse_task(
    request: Request,
    options: Annotated[ParseRequestOptions, Depends(parse_request_form)],
):
    """MinerU 3.x official async task submission endpoint."""
    task = await _admit_and_submit_official(request, options, is_async=True)
    queued_ahead = queue_manager.get_queued_ahead(task.id)
    payload = to_official_status_payload(
        _task_to_record(task),
        request,
        queued_ahead=0 if queued_ahead is None else queued_ahead,
    )
    payload["message"] = "Task submitted successfully"
    return JSONResponse(status_code=202, content=payload)


@app.post("/file_parse")
async def mineru_compatible_file_parse(
    request: Request,
    options: Annotated[ParseRequestOptions, Depends(parse_request_form)],
    async_mode: Annotated[bool, Form(alias="async")] = False,
):
    """MinerU compatible file_parse endpoint (sync by default, optional async flag)."""
    task = await _admit_and_submit_official(request, options, is_async=async_mode)

    if async_mode:
        queued_ahead = queue_manager.get_queued_ahead(task.id)
        payload = to_official_status_payload(
            _task_to_record(task),
            request,
            queued_ahead=0 if queued_ahead is None else queued_ahead,
        )
        payload["message"] = "Task submitted successfully"
        return JSONResponse(status_code=202, content=payload)

    result_task = await scheduler.wait_for_task(task.id)
    if result_task is None:
        payload = to_official_status_payload(_task_to_record(task), request)
        payload["message"] = "Task manager became unavailable while waiting for result"
        payload["error"] = "Task manager became unavailable while waiting for result"
        return JSONResponse(status_code=503, content=payload)

    rec = _task_to_record(result_task)
    if result_task.status != TaskStatus.COMPLETED:
        payload = to_official_status_payload(rec, request)
        payload["message"] = "Task execution failed"
        return JSONResponse(status_code=409, content=payload)

    return await build_completed_result_response(rec, request, sync_file_parse=True)


@app.get("/tasks/{task_id}", name="get_async_task_status")
async def compat_task_status(request: Request, task_id: str):
    """MinerU 3.x official task status endpoint."""
    rec = await _resolve_task_record(task_id, include_result=False)
    if rec is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if rec["status"] == "pending":
        ahead = queue_manager.get_queued_ahead(task_id)
        queued_ahead = 0 if ahead is None else ahead
    else:
        queued_ahead = 0
    return to_official_status_payload(rec, request, queued_ahead=queued_ahead)


@app.get("/tasks/{task_id}/result", name="get_async_task_result")
async def compat_task_result(request: Request, task_id: str):
    """MinerU 3.x official task result endpoint."""
    rec = await _resolve_task_record(task_id, include_result=False)
    if rec is None:
        raise HTTPException(status_code=404, detail="Task not found")

    if rec["status"] != "completed":
        return build_non_completed_result_response(rec, request)

    if not rec.get("result_path") and rec.get("result") is None:
        rec = await _resolve_task_record(task_id, include_result=True)
        if rec is None:
            raise HTTPException(status_code=404, detail="Task not found")

    return await build_completed_result_response(rec, request, sync_file_parse=False)


@app.get("/health")
async def health():
    """MinerU 3.x compatible health check endpoint."""
    if not scheduler.is_healthy():
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "version": app.version,
                "error": "Task dispatcher is not running",
            },
        )

    stats = await database.get_task_stats()
    enabled_capacity = sum(
        inst.max_concurrency for inst in instance_pool.get_all() if inst.enabled
    )
    return {
        "status": "healthy",
        "version": app.version,
        "protocol_version": API_PROTOCOL_VERSION,
        "queued_tasks": queue_manager.size(),
        "processing_tasks": len(scheduler.get_all_running_tasks()),
        "completed_tasks": stats.get("completed", 0),
        "failed_tasks": stats.get("failed", 0),
        "max_concurrent_requests": enabled_capacity,
        "processing_window_size": DEFAULT_PROCESSING_WINDOW_SIZE,
        "task_retention_seconds": settings.task_retention_seconds,
        "task_cleanup_interval_seconds": settings.task_cleanup_interval_seconds,
    }


static_dir = settings.static_dir


@app.get("/ui")
async def serve_frontend_root():
    """Serve frontend application."""
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"error": "Frontend not built", "message": "Run 'npm run build' in the ui directory"}


if os.path.exists(static_dir):
    app.mount("/ui", StaticFiles(directory=static_dir, html=True), name="ui")


@app.get("/")
async def root():
    """Root endpoint - redirect to UI."""
    return {"message": "Welcome to MinerU Center", "ui": "/ui", "api": "/docs"}
