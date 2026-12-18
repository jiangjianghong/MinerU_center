"""In-memory bounded cache for debug task results.

Debug results are large (may embed base64 images) and are NOT persisted to the
database by the normal task flow, so they are kept here briefly for polling.
"""
import time
from typing import Any

MAX_ENTRIES = 10
TTL_SECONDS = 1800  # 30 minutes

_store: dict[str, dict[str, Any]] = {}


def _now() -> float:
    return time.monotonic()


def _evict() -> None:
    now = _now()
    for key in [k for k, v in _store.items() if now - v["created_at"] > TTL_SECONDS]:
        _store.pop(key, None)
    while len(_store) > MAX_ENTRIES:
        oldest = min(_store, key=lambda k: _store[k]["created_at"])
        _store.pop(oldest, None)


def put(
    task_id: str,
    status: str,
    result: dict | None = None,
    error: str | None = None,
    *,
    result_path: str | None = None,
    result_content_type: str | None = None,
    instance_id: str | None = None,
    instance_name: str | None = None,
) -> None:
    _store[task_id] = {
        "status": status,
        "result": result,
        "error": error,
        "result_path": result_path,
        "result_content_type": result_content_type,
        "instance_id": instance_id,
        "instance_name": instance_name,
        "created_at": _now(),
    }
    _evict()


def get(task_id: str) -> dict[str, Any] | None:
    entry = _store.get(task_id)
    if entry is None:
        return None
    if _now() - entry["created_at"] > TTL_SECONDS:
        _store.pop(task_id, None)
        return None
    return entry


def clear() -> None:
    _store.clear()
