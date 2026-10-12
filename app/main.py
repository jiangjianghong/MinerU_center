import asyncio
import base64
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, UploadFile, File, Form, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware

from .config import settings
from .models.config import CenterConfig
from .models.instance import InstanceStatus
from .models.task import Task, TaskStatus
from .services.queue_manager import QueueManager
from .services.instance_pool import InstancePool
from .services.scheduler import Scheduler
from .services import database
from .api import tasks_router, instances_router, config_router, stats_router, debug_router
from .utils.time import to_utc_iso
from .utils.envelope import build_envelope, envelope_status
from .utils.request_source import get_client_ip

# Setup logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Global instances
config = CenterConfig()
queue_manager = QueueManager()
instance_pool = InstancePool()
scheduler = Scheduler(queue_manager, instance_pool, config)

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

    # Initialize database
    await database.init_database()
    legacy_urls = await database.clear_legacy_request_urls()
    if legacy_urls:
        logger.warning("Cleared %s legacy backend request URLs", legacy_urls)
    interrupted = await database.fail_interrupted_tasks(
        "Service restarted before task completion"
    )
    if interrupted:
        logger.warning("Marked %s interrupted tasks as failed", interrupted)

    # Load config
    config = await database.load_config()
    scheduler.config = config
    logger.info(f"Loaded config from database: task_timeout={config.task_timeout}s")

    # Load instances
    instances = await database.load_instances()
    for inst_data in instances:
        instance = instance_pool.add_instance(
            inst_data["url"], inst_data["name"],
            backend=inst_data.get("backend", "pipeline"),
            protocol=inst_data.get("protocol", "file_parse"),
            api_key=inst_data.get("api_key"),
            model=inst_data.get("model"),
            poll_interval=inst_data.get("poll_interval", 3),
        )
        # Override the auto-generated ID with the persisted one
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

    # Startup
    logger.info("Starting MinerU Center...")

    # Load persisted data from SQLite
    await load_persisted_data()

    await scheduler.start()
    health_check_task = asyncio.create_task(health_check_loop())
    logger.info("MinerU Center started successfully")

    yield

    # Shutdown
    logger.info("Shutting down MinerU Center...")
    await scheduler.stop()
    if health_check_task:
        health_check_task.cancel()
        try:
            await health_check_task
        except asyncio.CancelledError:
            pass
    logger.info("MinerU Center shut down successfully")


# Create FastAPI app
app = FastAPI(
    title="MinerU Center",
    description="Unified management center for multiple MinerU instances",
    version="1.0.0",
    lifespan=lifespan
)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register API routers
app.include_router(tasks_router)
app.include_router(instances_router)
app.include_router(config_router)
app.include_router(stats_router)
app.include_router(debug_router)


def _row_envelope(row: dict, base: str, include_results: bool) -> dict:
    """从 DB 行构造信封。"""
    base = base.rstrip("/")
    raw = row.get("result") or {}
    results = raw.get("results", {}) if include_results else {}
    file_names = list(raw.get("results", {}).keys())
    if not file_names and row.get("file_name"):
        file_names = [os.path.splitext(row["file_name"])[0]]
    # DB 存的是 TaskStatus 值（如 running）；对已是信封态或未知值做容错，避免 500。
    db_status = row["status"]
    try:
        status = envelope_status(db_status)
    except ValueError:
        status = db_status if db_status in {"pending", "processing", "completed", "failed"} else "pending"
    return {
        "task_id": row["id"],
        "status": status,
        "backend": raw.get("backend"),
        "file_names": file_names,
        "created_at": row.get("created_at"),
        "started_at": row.get("started_at"),
        "completed_at": row.get("completed_at"),
        "error": row.get("error"),
        "status_url": f"{base}/tasks/{row['id']}",
        "result_url": f"{base}/tasks/{row['id']}/result",
        "version": raw.get("version"),
        "results": results,
    }


async def _resolve_envelope(task_id: str, base: str, include_results: bool) -> dict | None:
    task = queue_manager.get(task_id) or scheduler.get_running_task(task_id)
    if task:
        return build_envelope(task, base, include_results=include_results)
    row = await database.get_task(task_id)
    if row:
        return _row_envelope(row, base, include_results)
    return None


@app.post("/file_parse")
async def mineru_compatible_file_parse(
    request: Request,
    files: UploadFile = File(...),
    return_middle_json: str = Form("false"),
    return_model_output: str = Form("false"),
    return_md: str = Form("true"),
    return_images: str = Form("false"),
    start_page_id: str = Form("0"),
    end_page_id: str = Form("99999"),
    parse_method: str = Form("auto"),
    lang_list: str = Form("ch"),
    output_dir: str = Form("."),
    backend: str = Form("pipeline"),
    async_mode: str = Form("false", alias="async"),
):
    """MinerU compatible file_parse endpoint.

    Accepts the same multipart/form-data payload as MinerU's /file_parse endpoint.
    Supports both sync and async modes via the 'async' form field.
    """
    # Read file content and encode to base64
    file_content = await files.read()
    encoded_file = await asyncio.to_thread(base64.b64encode, file_content)
    file_base64 = encoded_file.decode("utf-8")

    # Build payload with file data and form parameters
    payload = {
        "file_name": files.filename,
        "file_base64": file_base64,
        "return_middle_json": return_middle_json,
        "return_model_output": return_model_output,
        "return_md": return_md,
        "return_images": return_images,
        "start_page_id": start_page_id,
        "end_page_id": end_page_id,
        "parse_method": parse_method,
        "lang_list": lang_list,
        "output_dir": output_dir,
        "backend": backend,
    }

    is_async = async_mode.lower() == "true"

    # Check queue size limit
    if queue_manager.size() >= config.max_queue_size:
        return {"error": "Queue is full", "status": "error"}

    # Capture the caller before the task is dispatched to a MinerU instance.
    client_ip = get_client_ip(request)
    task = Task(payload=payload, request_url=client_ip)

    # Save task to database
    try:
        await database.save_task(
            task_id=task.id,
            status=task.status.value,
            priority=task.priority,
            payload=payload,
            file_name=files.filename,
            created_at=to_utc_iso(task.created_at),
            request_url=client_ip,
        )
    except Exception as e:
        logger.error(f"Failed to save task to database: {e}")

    # For sync mode, pre-register the future before enqueueing
    # to avoid race condition where task completes before wait_for_task
    if not is_async:
        scheduler.pre_register_task_future(task.id)

    queue_manager.enqueue(task)

    base = str(request.base_url)

    if is_async:
        # 异步：立即返回 pending 信封，下游用 status_url/result_url 轮询
        return build_envelope(task, base, include_results=False)

    # 同步：等待结果并归一化为信封
    result_task = await scheduler.wait_for_task(task.id)
    if result_task is None:
        raise HTTPException(status_code=500, detail="Task execution failed")
    include = result_task.status == TaskStatus.COMPLETED
    return build_envelope(result_task, base, include_results=include)


@app.get("/tasks/{task_id}")
async def compat_task_status(request: Request, task_id: str):
    """网关风格任务状态查询（不含 results 体）。"""
    env = await _resolve_envelope(task_id, str(request.base_url), include_results=False)
    if env is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return env


@app.get("/tasks/{task_id}/result")
async def compat_task_result(request: Request, task_id: str):
    """网关风格任务结果查询（含 results 体）。"""
    env = await _resolve_envelope(task_id, str(request.base_url), include_results=True)
    if env is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return env


# Health check endpoint
@app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "healthy"}


# Serve static files for frontend
static_dir = settings.static_dir


@app.get("/ui")
async def serve_frontend_root():
    """Serve frontend application."""
    index_path = os.path.join(static_dir, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return {"error": "Frontend not built", "message": "Run 'npm run build' in the ui directory"}


# Mount static files - must be after explicit routes but will handle /ui/* paths
if os.path.exists(static_dir):
    app.mount("/ui", StaticFiles(directory=static_dir, html=True), name="ui")


@app.get("/")
async def root():
    """Root endpoint - redirect to UI."""
    return {"message": "Welcome to MinerU Center", "ui": "/ui", "api": "/docs"}
