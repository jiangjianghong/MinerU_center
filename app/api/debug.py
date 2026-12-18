import asyncio
import logging
from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from ..models.config import CenterConfig
from ..models.task import Task, TaskStatus
from ..services import database, debug_store, task_store
from ..services.queue_manager import QueueManager
from ..services.scheduler import Scheduler
from ..utils.request_source import get_client_ip
from ..utils.time import to_utc_iso
from .tasks import get_config, get_queue_manager, get_scheduler

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/debug", tags=["debug"])

MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
_TERMINAL = ("completed", "failed", "timeout", "cancelled")
_capture_tasks: set = set()


@router.post("/tasks")
async def create_debug_task(
    request: Request,
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
    cfg: Annotated[CenterConfig, Depends(get_config)],
    file: UploadFile = File(...),
    backend: str = Form("auto"),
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
    if queue.size() >= cfg.max_queue_size:
        await task_store.close_upload_files([file])
        raise HTTPException(status_code=429, detail="Queue is full")

    task_id = str(uuid.uuid4())
    uploads = await task_store.save_upload_files(
        task_id, [file], max_bytes=MAX_UPLOAD_BYTES
    )
    normalized_backend = (backend or "").strip() or "auto"
    file_names = [item["stem"] for item in uploads]
    payload = {
        "uploads": uploads,
        "file_name": uploads[0]["original_name"],
        "backend": normalized_backend,
        "lang_list": [lang_list],
        "parse_method": parse_method,
        "start_page_id": start_page_id,
        "end_page_id": end_page_id,
        "return_md": return_md,
        "return_middle_json": return_middle_json,
        "return_images": return_images,
        "return_model_output": return_model_output,
    }

    task = Task(
        id=task_id,
        payload=payload,
        priority=priority if cfg.enable_priority else 5,
        request_url=get_client_ip(request),
        backend=normalized_backend,
        file_names=file_names,
        is_async=True,
    )

    try:
        await database.save_task(
            task_id=task.id,
            status=task.status.value,
            priority=task.priority,
            payload=payload,
            file_name=uploads[0]["original_name"],
            created_at=to_utc_iso(task.created_at),
            request_url=task.request_url,
            backend=normalized_backend,
            file_names=file_names,
            is_async=True,
        )
    except Exception as e:
        logger.error(f"Failed to save debug task: {e}")

    debug_store.put(task.id, TaskStatus.PENDING.value)
    sched.pre_register_task_future(task.id)
    capture = asyncio.create_task(_capture_result(sched, task.id))
    _capture_tasks.add(capture)
    capture.add_done_callback(_capture_tasks.discard)
    position = queue.enqueue(task)
    if hasattr(sched, "notify_wakeup"):
        sched.notify_wakeup()

    return {"task_id": task.id, "status": TaskStatus.PENDING.value, "position": position}


async def _capture_result(sched: Scheduler, task_id: str) -> None:
    try:
        task = await sched.wait_for_task(task_id)
        if task is None:
            debug_store.put(task_id, "failed", error="Task not found")
            return
        status = task.status.value if hasattr(task.status, "value") else str(task.status)
        if status == TaskStatus.COMPLETED.value:
            debug_store.put(
                task_id,
                status,
                result=task.result,
                result_path=task.result_path,
                result_content_type=task.result_content_type,
            )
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
        result_path = entry.get("result_path")
        if result_path and "zip" not in (entry.get("result_content_type") or "").lower():
            try:
                abs_path = task_store.resolve_path(result_path)
                if abs_path.is_file():
                    return await task_store.stream_wrapped_json_result(
                        {
                            "task_id": task_id,
                            "status": entry["status"],
                            "position": None,
                            "error": entry["error"],
                        },
                        "result",
                        abs_path,
                    )
            except ValueError:
                pass
        return {
            "task_id": task_id,
            "status": entry["status"],
            "position": None,
            "result": entry["result"],
            "error": entry["error"],
        }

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
