"""SQLite database service for persistent storage."""

import os
import json
import aiosqlite
from typing import Any
from datetime import datetime

from ..models.config import CenterConfig
from ..utils.time import to_utc_iso, utc_now

# Database file path
DB_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "data", "mineru_center.db")


async def init_database() -> None:
    """Initialize the database and create tables."""
    # Ensure data directory exists
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

    async with aiosqlite.connect(DB_PATH) as db:
        # Config table - stores key-value pairs
        await db.execute("""
            CREATE TABLE IF NOT EXISTS config (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        # Instances table - stores MinerU instances
        await db.execute("""
            CREATE TABLE IF NOT EXISTS instances (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                enabled INTEGER DEFAULT 1,
                total_tasks INTEGER DEFAULT 0,
                failed_tasks INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )
        """)

        # Migrate: add backend column if missing
        try:
            await db.execute("ALTER TABLE instances ADD COLUMN backend TEXT DEFAULT 'pipeline'")
        except Exception:
            pass  # Column already exists

        # Migrate: add protocol-related columns if missing
        for ddl in (
            "ALTER TABLE instances ADD COLUMN protocol TEXT DEFAULT 'file_parse'",
            "ALTER TABLE instances ADD COLUMN api_key TEXT",
            "ALTER TABLE instances ADD COLUMN model TEXT",
            "ALTER TABLE instances ADD COLUMN poll_interval INTEGER DEFAULT 3",
            "ALTER TABLE instances ADD COLUMN max_concurrency INTEGER DEFAULT 1",
            "ALTER TABLE instances ADD COLUMN schedule_priority INTEGER DEFAULT 0",
        ):
            try:
                await db.execute(ddl)
            except Exception:
                pass  # Column already exists

        # Tasks table - stores task history
        await db.execute("""
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                status TEXT NOT NULL DEFAULT 'pending',
                priority INTEGER NOT NULL DEFAULT 5,
                payload TEXT,
                file_name TEXT,
                created_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                instance_id TEXT,
                instance_name TEXT,
                error TEXT,
                retry_count INTEGER DEFAULT 0,
                duration REAL,
                request_url TEXT
            )
        """)

        try:
            await db.execute("ALTER TABLE tasks ADD COLUMN request_url TEXT")
        except Exception:
            pass

        try:
            await db.execute("ALTER TABLE tasks ADD COLUMN result TEXT")
        except Exception:
            pass

        # Create indexes for tasks table
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)
        """)
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_tasks_created_at ON tasks(created_at)
        """)
        await db.execute("""
            CREATE INDEX IF NOT EXISTS idx_tasks_status_created_at
            ON tasks(status, created_at DESC)
        """)

        await db.commit()


async def load_config() -> CenterConfig:
    """Load configuration from database."""
    config_data = {}

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT key, value FROM config") as cursor:
                async for row in cursor:
                    key, value = row
                    # Parse JSON value
                    try:
                        config_data[key] = json.loads(value)
                    except json.JSONDecodeError:
                        config_data[key] = value
    except Exception:
        pass

    return CenterConfig(**config_data) if config_data else CenterConfig()


async def save_config(config: CenterConfig) -> None:
    """Save configuration to database."""
    async with aiosqlite.connect(DB_PATH) as db:
        for key, value in config.model_dump().items():
            await db.execute(
                "INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)",
                (key, json.dumps(value))
            )
        await db.commit()


async def load_instances() -> list[dict[str, Any]]:
    """Load instances from database."""
    instances = []

    try:
        async with aiosqlite.connect(DB_PATH) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM instances") as cursor:
                async for row in cursor:
                    instances.append({
                        "id": row["id"],
                        "name": row["name"],
                        "url": row["url"],
                        "enabled": bool(row["enabled"]),
                        "total_tasks": row["total_tasks"],
                        "failed_tasks": row["failed_tasks"],
                        "backend": row["backend"] if "backend" in row.keys() else "pipeline",
                        "protocol": row["protocol"] if "protocol" in row.keys() and row["protocol"] else "file_parse",
                        "api_key": row["api_key"] if "api_key" in row.keys() else None,
                        "model": row["model"] if "model" in row.keys() else None,
                        "poll_interval": row["poll_interval"] if "poll_interval" in row.keys() and row["poll_interval"] is not None else 3,
                        "max_concurrency": row["max_concurrency"] if "max_concurrency" in row.keys() and row["max_concurrency"] is not None else 1,
                        "schedule_priority": row["schedule_priority"] if "schedule_priority" in row.keys() and row["schedule_priority"] is not None else 0,
                    })
    except Exception:
        pass

    return instances


async def save_instance(instance_id: str, name: str, url: str, enabled: bool = True,
                        total_tasks: int = 0, failed_tasks: int = 0,
                        backend: str = "pipeline", protocol: str = "file_parse",
                        api_key: str | None = None, model: str | None = None,
                        poll_interval: int = 3, max_concurrency: int = 1,
                        schedule_priority: int = 0) -> None:
    """Save or update an instance in database."""
    from datetime import datetime

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO instances
            (id, name, url, enabled, total_tasks, failed_tasks, created_at,
             backend, protocol, api_key, model, poll_interval, max_concurrency, schedule_priority)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (instance_id, name, url, int(enabled), total_tasks, failed_tasks,
              to_utc_iso(utc_now()), backend, protocol, api_key, model, poll_interval,
              max_concurrency, schedule_priority))
        await db.commit()


async def delete_instance(instance_id: str) -> None:
    """Delete an instance from database."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM instances WHERE id = ?", (instance_id,))
        await db.commit()


async def update_instance_enabled(instance_id: str, enabled: bool) -> None:
    """Update instance enabled status."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE instances SET enabled = ? WHERE id = ?",
            (int(enabled), instance_id)
        )
        await db.commit()


async def update_instance_config(instance_id: str, name: str | None = None,
                                  url: str | None = None, backend: str | None = None,
                                  protocol: str | None = None, api_key: str | None = None,
                                  model: str | None = None, poll_interval: int | None = None,
                                  max_concurrency: int | None = None,
                                  schedule_priority: int | None = None) -> None:
    """Update instance configuration (name, url, backend)."""
    updates = []
    params = []
    if name is not None:
        updates.append("name = ?")
        params.append(name)
    if url is not None:
        updates.append("url = ?")
        params.append(url)
    if backend is not None:
        updates.append("backend = ?")
        params.append(backend)
    if protocol is not None:
        updates.append("protocol = ?"); params.append(protocol)
    if api_key is not None:
        updates.append("api_key = ?"); params.append(api_key)
    if model is not None:
        updates.append("model = ?"); params.append(model)
    if poll_interval is not None:
        updates.append("poll_interval = ?"); params.append(poll_interval)
    if max_concurrency is not None:
        updates.append("max_concurrency = ?")
        params.append(max_concurrency)
    if schedule_priority is not None:
        updates.append("schedule_priority = ?")
        params.append(schedule_priority)

    if not updates:
        return

    params.append(instance_id)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            f"UPDATE instances SET {', '.join(updates)} WHERE id = ?",
            tuple(params)
        )
        await db.commit()


async def update_instance_stats(instance_id: str, total_tasks: int, failed_tasks: int) -> None:
    """Update instance task statistics."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE instances SET total_tasks = ?, failed_tasks = ? WHERE id = ?",
            (total_tasks, failed_tasks, instance_id)
        )
        await db.commit()


# ============================================
# Task-related database functions
# ============================================

async def save_task(task_id: str, status: str, priority: int, payload: dict | None,
                    file_name: str | None, created_at: str, started_at: str | None = None,
                    completed_at: str | None = None, instance_id: str | None = None,
                    instance_name: str | None = None, error: str | None = None,
                    retry_count: int = 0, duration: float | None = None,
                    request_url: str | None = None) -> None:
    """Save or update a task record in the database.

    Note: payload should NOT include file_base64 to avoid large data storage.
    """
    # Remove file_base64 from payload if present
    if payload:
        payload = {k: v for k, v in payload.items() if k != 'file_base64'}

    payload_json = json.dumps(payload) if payload else None

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT OR REPLACE INTO tasks
            (id, status, priority, payload, file_name, created_at, started_at,
             completed_at, instance_id, instance_name, error, retry_count, duration, request_url)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (task_id, status, priority, payload_json, file_name, created_at,
              started_at, completed_at, instance_id, instance_name, error,
              retry_count, duration, request_url))
        await db.commit()


async def update_task_status(task_id: str, status: str, **kwargs) -> None:
    """Update task status and optional fields.

    Allowed kwargs: started_at, completed_at, instance_id, instance_name,
                   error, retry_count, duration
    """
    updates = ["status = ?"]
    params = [status]

    allowed_fields = ['started_at', 'completed_at', 'instance_id', 'instance_name',
                      'error', 'retry_count', 'duration', 'request_url', 'result']

    for field in allowed_fields:
        if field in kwargs:
            updates.append(f"{field} = ?")
            value = kwargs[field]
            if field == 'result' and value is not None and not isinstance(value, str):
                value = json.dumps(value)
            params.append(value)

    params.append(task_id)

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            f"UPDATE tasks SET {', '.join(updates)} WHERE id = ?",
            tuple(params)
        )
        await db.commit()


async def get_task(task_id: str) -> dict[str, Any] | None:
    """按 ID 取单个任务（含反序列化的 result）。"""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)) as cursor:
            row = await cursor.fetchone()
            if not row:
                return None
            keys = row.keys()
            data = {k: row[k] for k in keys}
            if "result" in keys and row["result"]:
                try:
                    data["result"] = json.loads(row["result"])
                except (json.JSONDecodeError, TypeError):
                    data["result"] = None
            else:
                data["result"] = None
            return data


async def get_tasks_by_status(status: str | None = None, page: int = 1,
                               page_size: int = 50) -> tuple[list[dict[str, Any]], int]:
    """Get tasks with optional status filter, with pagination.

    Args:
        status: Filter by status (None for all tasks)
        page: Page number (1-indexed)
        page_size: Number of items per page

    Returns:
        Tuple of (tasks list, total count)
    """
    tasks = []
    offset = (page - 1) * page_size

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row

        # Build query based on status filter
        fields = "id, status, priority, file_name, created_at, started_at, completed_at, instance_id, instance_name, error, retry_count, duration, request_url"
        if status:
            # For "failed" status, also include "timeout" status
            if status == 'failed':
                count_query = "SELECT COUNT(*) FROM tasks WHERE status IN ('failed', 'timeout')"
                data_query = f"""
                    SELECT {fields} FROM tasks
                    WHERE status IN ('failed', 'timeout')
                    ORDER BY created_at DESC
                    LIMIT ? OFFSET ?
                """
                count_params = ()
                data_params = (page_size, offset)
            else:
                count_query = "SELECT COUNT(*) FROM tasks WHERE status = ?"
                data_query = f"""
                    SELECT {fields} FROM tasks
                    WHERE status = ?
                    ORDER BY created_at DESC
                    LIMIT ? OFFSET ?
                """
                count_params = (status,)
                data_params = (status, page_size, offset)
        else:
            count_query = "SELECT COUNT(*) FROM tasks"
            data_query = f"""
                SELECT {fields} FROM tasks
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
            """
            count_params = ()
            data_params = (page_size, offset)

        # Get total count
        async with db.execute(count_query, count_params) as cursor:
            row = await cursor.fetchone()
            total = row[0] if row else 0

        # Get paginated data
        async with db.execute(data_query, data_params) as cursor:
            async for row in cursor:
                task_data = {
                    "id": row["id"],
                    "status": row["status"],
                    "priority": row["priority"],
                    "file_name": row["file_name"],
                    "created_at": row["created_at"],
                    "started_at": row["started_at"],
                    "completed_at": row["completed_at"],
                    "instance_id": row["instance_id"],
                    "instance_name": row["instance_name"],
                    "error": row["error"],
                    "retry_count": row["retry_count"],
                    "duration": row["duration"],
                    "request_url": row["request_url"],
                }
                tasks.append(task_data)

    return tasks, total


async def fail_interrupted_tasks(error: str) -> int:
    """Mark tasks that cannot be resumed after a process restart as failed."""
    completed_at = to_utc_iso(utc_now())
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """UPDATE tasks SET status = 'failed', completed_at = ?, error = ?
               WHERE status IN ('pending', 'running')""",
            (completed_at, error),
        )
        await db.commit()
        return cursor.rowcount


async def clear_legacy_request_urls() -> int:
    """Remove old backend URLs that were stored before request_url meant client IP."""
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """UPDATE tasks SET request_url = NULL
               WHERE request_url IS NOT NULL AND request_url LIKE '%/file_parse'"""
        )
        await db.commit()
        return cursor.rowcount


async def get_task_stats() -> dict[str, int]:
    """Get task statistics by status.

    Returns:
        Dictionary with counts for each status
    """
    stats = {
        "total": 0,
        "pending": 0,
        "running": 0,
        "completed": 0,
        "failed": 0,  # Includes both "failed" and "timeout"
        "cancelled": 0
    }

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT status, COUNT(*) as count
            FROM tasks
            GROUP BY status
        """) as cursor:
            async for row in cursor:
                status, count = row
                stats["total"] += count
                if status == "pending":
                    stats["pending"] = count
                elif status == "running":
                    stats["running"] = count
                elif status == "completed":
                    stats["completed"] = count
                elif status in ("failed", "timeout"):
                    stats["failed"] += count
                elif status == "cancelled":
                    stats["cancelled"] = count

    return stats


async def get_pending_tasks_position(task_id: str) -> int:
    """Get the position of a pending task in the queue (how many tasks are ahead).

    Returns the number of tasks with:
    - Higher priority, OR
    - Same priority but created earlier
    """
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row

        # First get the task's priority and created_at
        async with db.execute(
            "SELECT priority, created_at FROM tasks WHERE id = ?",
            (task_id,)
        ) as cursor:
            row = await cursor.fetchone()
            if not row:
                return -1
            priority = row["priority"]
            created_at = row["created_at"]

        # Count tasks ahead in queue
        async with db.execute("""
            SELECT COUNT(*) FROM tasks
            WHERE status = 'pending'
            AND (priority > ? OR (priority = ? AND created_at < ?))
        """, (priority, priority, created_at)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else 0
