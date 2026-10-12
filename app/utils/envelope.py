# app/utils/envelope.py
import os
from typing import Any

from ..models.task import Task, TaskStatus
from .time import to_utc_iso

_STATUS_MAP = {
    TaskStatus.PENDING: "pending",
    TaskStatus.RUNNING: "processing",
    TaskStatus.COMPLETED: "completed",
    TaskStatus.FAILED: "failed",
    TaskStatus.TIMEOUT: "failed",
    TaskStatus.CANCELLED: "failed",
}


def envelope_status(status: TaskStatus | str) -> str:
    if isinstance(status, str):
        status = TaskStatus(status)
    return _STATUS_MAP.get(status, "pending")


def _file_names(task: Task, results: dict) -> list[str]:
    if results:
        return list(results.keys())
    name = (task.payload or {}).get("file_name")
    if name:
        return [os.path.splitext(name)[0]]
    return []


def assemble_envelope(*, task_id, status, backend, version, file_names,
                      created_at, started_at, completed_at, error, results,
                      base) -> dict:
    """唯一的信封装配器：拥有键集与 URL 格式，Task 与 DB 行两条路径共用。"""
    base = base.rstrip("/")
    return {
        "task_id": task_id,
        "status": status,
        "backend": backend,
        "file_names": file_names,
        "created_at": created_at,
        "started_at": started_at,
        "completed_at": completed_at,
        "error": error,
        "status_url": f"{base}/tasks/{task_id}",
        "result_url": f"{base}/tasks/{task_id}/result",
        "version": version,
        "results": results,
    }


def build_envelope(task: Task, request_base: str, *, include_results: bool) -> dict[str, Any]:
    raw = task.result or {}
    results = raw.get("results", {}) if include_results else {}
    return assemble_envelope(
        task_id=task.id,
        status=envelope_status(task.status),
        backend=raw.get("backend"),
        version=raw.get("version"),
        file_names=_file_names(task, raw.get("results", {})),
        created_at=to_utc_iso(task.created_at),
        started_at=to_utc_iso(task.started_at),
        completed_at=to_utc_iso(task.completed_at),
        error=task.error,
        results=results,
        base=request_base,
    )
