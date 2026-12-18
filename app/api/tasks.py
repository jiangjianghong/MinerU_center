from fastapi import APIRouter, HTTPException, Depends, Request
from typing import Annotated
import os
import uuid

from ..config import settings
from ..models.task import Task, TaskCreate, TaskResponse, TaskStatus
from ..services.queue_manager import QueueManager
from ..services.scheduler import Scheduler
from ..services import database, task_store
from ..services.upstream.common import to_bool
from ..models.config import CenterConfig
from ..utils.time import to_utc_iso
from ..utils.request_source import get_client_ip
from ..utils.envelope import build_envelope

router = APIRouter(prefix="/api/tasks", tags=["tasks"])


def get_queue_manager() -> QueueManager:
    from ..main import queue_manager
    return queue_manager


def get_scheduler() -> Scheduler:
    from ..main import scheduler
    return scheduler


def get_config() -> CenterConfig:
    from ..main import config
    return config


@router.post("")
async def create_task(
    request: Request,
    task_create: TaskCreate,
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
    cfg: Annotated[CenterConfig, Depends(get_config)],
):
    """Submit a new task."""
    if queue.size() >= cfg.max_queue_size:
        raise HTTPException(status_code=429, detail="Queue is full")

    task_id = str(uuid.uuid4())
    payload = dict(task_create.payload or {})
    file_names: list[str] = []

    raw_b64 = payload.pop("file_base64", None)
    if raw_b64:
        upload_meta = await task_store.save_base64_upload(
            task_id,
            payload.get("file_name") or "document.pdf",
            raw_b64,
            max_bytes=cfg.max_upload_bytes,
        )
        payload["uploads"] = [upload_meta]
        payload["file_name"] = upload_meta["original_name"]
        file_names = [upload_meta["stem"]]
    elif payload.get("file_name"):
        file_names = [os.path.splitext(str(payload["file_name"]))[0]]

    backend = (payload.get("backend") or "").strip() if isinstance(payload.get("backend"), str) else ""
    backend = backend or "auto"
    payload["backend"] = backend

    is_async = bool(task_create.async_mode)
    response_format_zip = to_bool(payload.get("response_format_zip", False))

    task = Task(
        id=task_id,
        payload=payload,
        priority=task_create.priority if cfg.enable_priority else 5,
        request_url=get_client_ip(request),
        backend=backend,
        file_names=file_names,
        is_async=is_async,
        response_format_zip=response_format_zip,
    )

    file_name = payload.get("file_name")
    try:
        await database.save_task(
            task_id=task.id,
            status=task.status.value,
            priority=task.priority,
            payload=payload,
            file_name=file_name,
            created_at=to_utc_iso(task.created_at),
            request_url=task.request_url,
            backend=backend,
            file_names=file_names,
            is_async=is_async,
            response_format_zip=response_format_zip,
        )
    except Exception as e:
        import logging
        logging.error(f"Failed to save task to database: {e}")

    if not is_async:
        sched.pre_register_task_future(task.id)

    queue.enqueue(task)
    sched.notify_wakeup()

    base = str(request.base_url)

    if is_async:
        return build_envelope(task, base, include_results=False)

    completed_task = await sched.wait_for_task(task.id)
    if completed_task is None:
        raise HTTPException(status_code=500, detail="Task execution failed")

    if (
        completed_task.status == TaskStatus.COMPLETED
        and completed_task.result_path
        and not completed_task.response_format_zip
        and "zip" not in (completed_task.result_content_type or "").lower()
    ):
        try:
            abs_path = task_store.resolve_path(completed_task.result_path)
            if abs_path.is_file():
                env = build_envelope(completed_task, base, include_results=False)
                env.pop("version", None)
                env.pop("results", None)
                return await task_store.stream_merged_json_result(
                    env,
                    abs_path,
                    has_backend=bool(completed_task.result_has_backend),
                )
        except ValueError:
            pass

    include = completed_task.status == TaskStatus.COMPLETED
    return build_envelope(completed_task, base, include_results=include)


@router.post("/cleanup")
async def cleanup_expired_tasks(
    sched: Annotated[Scheduler, Depends(get_scheduler)],
):
    """Trigger immediate cleanup of expired terminal task artifacts."""
    cleaned = await sched.cleanup_expired_tasks()
    return {"cleaned": cleaned}


@router.get("/failed/list")
async def list_failed_tasks():
    """Get list of all failed tasks."""
    tasks, total = await database.get_tasks_by_status("failed", 1, 1000)
    return {
        "tasks": [
            {
                "id": task["id"],
                "task_id": task["id"],
                "status": task["status"],
                "priority": task["priority"],
                "error": task["error"],
                "retry_count": task["retry_count"],
                "created_at": to_utc_iso(task["created_at"]),
                "completed_at": to_utc_iso(task["completed_at"]),
                "request_url": task["request_url"],
            }
            for task in tasks
        ],
        "total": total,
    }


@router.get("/{task_id}")
async def get_task(
    task_id: str,
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
):
    """Get task status and result (falls back to SQLite for finished tasks)."""
    task = queue.get(task_id)
    if task:
        return TaskResponse(
            task_id=task.id,
            status=task.status,
            position=queue.get_position(task_id),
            error=task.error,
        )

    task = sched.get_running_task(task_id)
    if task:
        return TaskResponse(
            task_id=task.id,
            status=task.status,
            result=task.result,
            error=task.error,
        )

    row = await database.get_task(task_id, include_result=False)
    if not row:
        raise HTTPException(status_code=404, detail="Task not found")

    if row["status"] == TaskStatus.COMPLETED.value and not row.get("result_expired"):
        result_path = row.get("result_path")
        if result_path:
            is_zip = bool(row.get("response_format_zip")) or (
                "zip" in (row.get("result_content_type") or "").lower()
            )
            if is_zip:
                return TaskResponse(
                    task_id=row["id"],
                    status=row["status"],
                    result={"result_url": f"/tasks/{task_id}/result"},
                    error=row.get("error"),
                )
            try:
                abs_path = task_store.resolve_path(result_path)
                if abs_path.is_file():
                    return await task_store.stream_wrapped_json_result(
                        {
                            "task_id": row["id"],
                            "status": row["status"],
                            "position": None,
                            "error": row.get("error"),
                        },
                        "result",
                        abs_path,
                    )
            except ValueError:
                pass
        else:
            full_row = await database.get_task(task_id, include_result=True)
            if full_row:
                return TaskResponse(
                    task_id=full_row["id"],
                    status=full_row["status"],
                    result=full_row.get("result"),
                    error=full_row.get("error"),
                )

    return TaskResponse(
        task_id=row["id"],
        status=row["status"],
        error=row.get("error"),
    )


@router.get("")
async def list_tasks(
    queue: Annotated[QueueManager, Depends(get_queue_manager)],
    sched: Annotated[Scheduler, Depends(get_scheduler)],
    status: str | None = None,
    page: int = 1,
    page_size: int = 50,
):
    """Get list of tasks with pagination."""
    if status == "pending":
        tasks = []
        for position, task in enumerate(queue.get_all(), start=1):
            tasks.append({
                "task_id": task.id,
                "status": task.status,
                "priority": task.priority,
                "file_name": task.payload.get("file_name") if task.payload else None,
                "created_at": to_utc_iso(task.created_at),
                "position": position,
                "request_url": task.request_url,
            })

        total = len(tasks)
        start = (page - 1) * page_size
        end = start + page_size
        tasks = tasks[start:end]

        return {"tasks": tasks, "total": total, "page": page, "page_size": page_size}

    elif status == "running":
        tasks = []
        for task in sched.get_all_running_tasks():
            instance = None
            if task.instance_id:
                from ..main import instance_pool
                instance = instance_pool.get_instance(task.instance_id)

            tasks.append({
                "task_id": task.id,
                "status": task.status,
                "priority": task.priority,
                "file_name": task.payload.get("file_name") if task.payload else None,
                "created_at": to_utc_iso(task.created_at),
                "started_at": to_utc_iso(task.started_at),
                "instance_id": task.instance_id,
                "instance_name": instance.name if instance else None,
                "retry_count": task.retry_count,
                "request_url": task.request_url,
            })

        total = len(tasks)
        start = (page - 1) * page_size
        end = start + page_size
        tasks = tasks[start:end]

        return {"tasks": tasks, "total": total, "page": page, "page_size": page_size}

    else:
        db_tasks, total = await database.get_tasks_by_status(status, page, page_size)

        tasks = []
        for task in db_tasks:
            tasks.append({
                "id": task["id"],
                "task_id": task["id"],
                "status": task["status"],
                "priority": task["priority"],
                "file_name": task["file_name"],
                "created_at": to_utc_iso(task["created_at"]),
                "started_at": to_utc_iso(task["started_at"]),
                "completed_at": to_utc_iso(task["completed_at"]),
                "instance_id": task["instance_id"],
                "instance_name": task["instance_name"],
                "error": task["error"],
                "retry_count": task["retry_count"],
                "duration": task["duration"],
                "request_url": task["request_url"],
            })

        return {"tasks": tasks, "total": total, "page": page, "page_size": page_size}


@router.delete("/{task_id}")
async def cancel_task(
    task_id: str,
    sched: Annotated[Scheduler, Depends(get_scheduler)],
):
    """Cancel a task."""
    if await sched.cancel_task(task_id):
        return {"message": "Task cancelled", "task_id": task_id}
    raise HTTPException(status_code=404, detail="Task not found or already completed")


@router.post("/{task_id}/retry")
async def retry_task(
    task_id: str,
    sched: Annotated[Scheduler, Depends(get_scheduler)],
):
    """Retry a single failed task."""
    if await sched.retry_failed_task(task_id):
        return {"message": "Task requeued for retry", "task_id": task_id}
    raise HTTPException(status_code=404, detail="Failed task not found")


@router.post("/retry-all")
async def retry_all_tasks(
    sched: Annotated[Scheduler, Depends(get_scheduler)],
):
    """Retry all failed tasks."""
    count = await sched.retry_all_failed_tasks()
    return {"message": f"Requeued {count} tasks for retry", "count": count}
