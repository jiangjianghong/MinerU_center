import asyncio
import logging
from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from ..models.config import CenterConfig
from ..models.instance import InstanceStatus
from ..models.task import Task, TaskStatus
from ..services import database, debug_store, task_store
from ..services.instance_pool import InstancePool
from ..services.queue_manager import QueueManager
from ..services.scheduler import Scheduler
from ..utils.request_source import get_client_ip
from ..utils.time import to_utc_iso
from .tasks import get_config, get_queue_manager, get_scheduler

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/debug", tags=["debug"])

_DEFAULT_MAX_UPLOAD_BYTES = 1024 * 1024 * 1024
MAX_UPLOAD_BYTES = _DEFAULT_MAX_UPLOAD_BYTES
_TERMINAL = ("completed", "failed", "timeout", "cancelled")
_capture_tasks: set = set()


def get_instance_pool() -> InstancePool:
    from ..main import instance_pool
    return instance_pool


def _resolve_instance_name(pool: InstancePool, instance_id: str | None) -> str | None:
    if not instance_id:
        return None
    inst = pool.get_instance(instance_id)
    return inst.name if inst is not None else None


@router.post("/tasks")
async def create_debug_task(
    request: Request,
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
    cfg: Annotated[CenterConfig, Depends(get_config)],
    pool: Annotated[InstancePool, Depends(get_instance_pool)],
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
    instance_id: str | None = Form(None),
):
    if queue.size() >= cfg.max_queue_size:
        await task_store.close_upload_files([file])
        raise HTTPException(status_code=429, detail="Queue is full")

    target_inst_id = (instance_id or "").strip() or None
    target_inst_name: str | None = None
    if target_inst_id:
        target_inst = pool.get_instance(target_inst_id)
        if target_inst is None:
            await task_store.close_upload_files([file])
            raise HTTPException(status_code=404, detail="Target instance not found")
        if not target_inst.enabled or target_inst.status not in (
            InstanceStatus.IDLE,
            InstanceStatus.BUSY,
        ):
            await task_store.close_upload_files([file])
            raise HTTPException(status_code=400, detail="Target instance is not available")
        target_inst_name = target_inst.name

    effective_max_bytes = (
        MAX_UPLOAD_BYTES
        if MAX_UPLOAD_BYTES != _DEFAULT_MAX_UPLOAD_BYTES
        else cfg.max_upload_bytes
    )
    task_id = str(uuid.uuid4())
    uploads = await task_store.save_upload_files(
        task_id, [file], max_bytes=effective_max_bytes
    )
    normalized_backend = (backend or "").strip() or "auto"
    normalized_lang = (lang_list or "").strip() or "ch"
    file_names = [item["stem"] for item in uploads]
    payload = {
        "uploads": uploads,
        "file_name": uploads[0]["original_name"],
        "backend": normalized_backend,
        "lang_list": [normalized_lang],
        "parse_method": parse_method,
        "start_page_id": start_page_id,
        "end_page_id": end_page_id,
        "return_md": return_md,
        "return_middle_json": return_middle_json,
        "return_images": return_images,
        "return_model_output": return_model_output,
        "target_instance_id": target_inst_id,
    }

    task = Task(
        id=task_id,
        payload=payload,
        priority=priority if cfg.enable_priority else 5,
        request_url=get_client_ip(request),
        target_instance_id=target_inst_id,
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

    debug_store.put(
        task.id,
        TaskStatus.PENDING.value,
        instance_id=target_inst_id,
        instance_name=target_inst_name,
    )
    sched.pre_register_task_future(task.id)
    capture = asyncio.create_task(_capture_result(sched, pool, task.id))
    _capture_tasks.add(capture)
    capture.add_done_callback(_capture_tasks.discard)
    position = queue.enqueue(task)
    if hasattr(sched, "notify_wakeup"):
        sched.notify_wakeup()

    return {
        "task_id": task.id,
        "status": TaskStatus.PENDING.value,
        "position": position,
        "instance_id": target_inst_id,
        "instance_name": target_inst_name,
    }


async def _capture_result(sched: Scheduler, pool: InstancePool, task_id: str) -> None:
    try:
        task = await sched.wait_for_task(task_id)
        if task is None:
            debug_store.put(task_id, "failed", error="Task not found")
            return
        status = task.status.value if hasattr(task.status, "value") else str(task.status)
        inst_id = task.instance_id or task.target_instance_id
        inst_name = _resolve_instance_name(pool, inst_id)
        if status == TaskStatus.COMPLETED.value:
            debug_store.put(
                task_id,
                status,
                result=task.result,
                result_path=task.result_path,
                result_content_type=task.result_content_type,
                instance_id=inst_id,
                instance_name=inst_name,
            )
        else:
            debug_store.put(
                task_id,
                status,
                error=task.error,
                instance_id=inst_id,
                instance_name=inst_name,
            )
    except Exception as e:
        logger.error(f"Debug capture failed for {task_id}: {e}")
        debug_store.put(task_id, "failed", error=str(e))


@router.get("/tasks/{task_id}")
async def get_debug_task(
    task_id: str,
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
    pool: Annotated[InstancePool, Depends(get_instance_pool)],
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
                            "instance_id": entry.get("instance_id"),
                            "instance_name": entry.get("instance_name"),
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
            "instance_id": entry.get("instance_id"),
            "instance_name": entry.get("instance_name"),
        }

    running_task = sched.get_running_task(task_id)
    if running_task:
        inst_id = running_task.instance_id or running_task.target_instance_id
        return {
            "task_id": task_id,
            "status": "running",
            "position": None,
            "result": None,
            "error": None,
            "instance_id": inst_id,
            "instance_name": _resolve_instance_name(pool, inst_id),
        }

    queued_task = queue.get(task_id)
    if queued_task:
        inst_id = queued_task.target_instance_id
        return {
            "task_id": task_id,
            "status": "pending",
            "position": queue.get_position(task_id),
            "result": None,
            "error": None,
            "instance_id": inst_id,
            "instance_name": _resolve_instance_name(pool, inst_id),
        }

    if entry:
        return {
            "task_id": task_id,
            "status": entry["status"],
            "position": None,
            "result": entry["result"],
            "error": entry["error"],
            "instance_id": entry.get("instance_id"),
            "instance_name": entry.get("instance_name"),
        }

    raise HTTPException(status_code=404, detail="Debug task not found")
