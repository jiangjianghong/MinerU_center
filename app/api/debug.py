import asyncio
import base64
import logging
from typing import Annotated

from fastapi import APIRouter, HTTPException, Depends, Request, UploadFile, File, Form

from ..models.task import Task, TaskStatus
from ..services.queue_manager import QueueManager
from ..services.scheduler import Scheduler
from ..services import database, debug_store
from ..models.config import CenterConfig
from ..utils.time import to_utc_iso
from ..utils.request_source import get_client_ip
from .tasks import get_queue_manager, get_scheduler, get_config

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/debug", tags=["debug"])

MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
_TERMINAL = ("completed", "failed", "timeout", "cancelled")
# Keep strong references to in-flight capture tasks so they are not garbage
# collected mid-execution (asyncio only holds a weak reference).
_capture_tasks: set = set()


@router.post("/tasks")
async def create_debug_task(
    request: Request,
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
    cfg: Annotated[CenterConfig, Depends(get_config)],
    file: UploadFile = File(...),
    backend: str = Form("vllm-async-engine"),
    lang_list: str = Form("ch"),
    parse_method: str = Form("auto"),
    return_md: str = Form("true"),
    return_middle_json: str = Form("true"),
    return_images: str = Form("true"),
    return_model_output: str = Form("false"),
    priority: int = Form(5),
    start_page_id: str = Form("0"),
    end_page_id: str = Form("99999"),
):
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large")
    if queue.size() >= cfg.max_queue_size:
        raise HTTPException(status_code=429, detail="Queue is full")

    encoded = await asyncio.to_thread(base64.b64encode, content)
    payload = {
        "file_name": file.filename,
        "file_base64": encoded.decode("utf-8"),
        "backend": backend,
        "lang_list": lang_list,
        "parse_method": parse_method,
        "start_page_id": start_page_id,
        "end_page_id": end_page_id,
        "return_md": return_md,
        "return_middle_json": return_middle_json,
        "return_images": return_images,
        "return_model_output": return_model_output,
    }

    task = Task(
        payload=payload,
        priority=priority if cfg.enable_priority else 5,
        request_url=get_client_ip(request),
    )

    try:
        await database.save_task(
            task_id=task.id, status=task.status.value, priority=task.priority,
            payload=payload, file_name=file.filename,
            created_at=to_utc_iso(task.created_at), request_url=task.request_url,
        )
    except Exception as e:
        logger.error(f"Failed to save debug task: {e}")

    debug_store.put(task.id, TaskStatus.PENDING.value)
    sched.pre_register_task_future(task.id)
    capture = asyncio.create_task(_capture_result(sched, task.id))
    _capture_tasks.add(capture)
    capture.add_done_callback(_capture_tasks.discard)
    position = queue.enqueue(task)

    return {"task_id": task.id, "status": TaskStatus.PENDING.value, "position": position}


async def _capture_result(sched: Scheduler, task_id: str) -> None:
    try:
        task = await sched.wait_for_task(task_id)
        if task is None:
            debug_store.put(task_id, "failed", error="Task not found")
            return
        status = task.status.value if hasattr(task.status, "value") else str(task.status)
        if status == TaskStatus.COMPLETED.value:
            debug_store.put(task_id, status, result=task.result)
        else:
            debug_store.put(task_id, status, error=task.error)
    except Exception as e:
        logger.error(f"Debug capture failed for {task_id}: {e}")
        debug_store.put(task_id, "failed", error=str(e))


@router.get("/tasks/{task_id}")
async def get_debug_task(
    task_id: str,
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
):
    entry = debug_store.get(task_id)
    if entry and entry["status"] in _TERMINAL:
        return {"task_id": task_id, "status": entry["status"], "position": None,
                "result": entry["result"], "error": entry["error"]}

    if sched.get_running_task(task_id):
        return {"task_id": task_id, "status": "running", "position": None,
                "result": None, "error": None}

    if queue.get(task_id):
        return {"task_id": task_id, "status": "pending",
                "position": queue.get_position(task_id), "result": None, "error": None}

    if entry:
        return {"task_id": task_id, "status": entry["status"], "position": None,
                "result": entry["result"], "error": entry["error"]}

    raise HTTPException(status_code=404, detail="Debug task not found")
