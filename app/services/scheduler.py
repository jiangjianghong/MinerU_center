import asyncio
from contextlib import suppress
from datetime import timedelta
import inspect
import logging
from typing import TYPE_CHECKING, Any

from ..config import settings
from ..models.task import Task, TaskStatus
from .upstream import (
    NonRetryableUpstreamError,
    UpstreamResult,
    get_protocol,
    resolve_backend,
    resolve_upstream_protocol_name,
)
from . import database, task_store
from ..utils.time import to_utc_iso, utc_now

if TYPE_CHECKING:
    from .queue_manager import QueueManager
    from .instance_pool import InstancePool
    from ..models.config import CenterConfig

logger = logging.getLogger(__name__)


async def _call_protocol_execute(
    protocol: Any,
    instance: Any,
    payload: dict[str, Any],
    *,
    timeout: int,
    task_id: str,
    on_update: Any,
) -> Any:
    """Invoke protocol.execute while staying compatible with minimal test mocks."""
    try:
        params = inspect.signature(protocol.execute).parameters
        accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {"timeout": timeout}
        if accepts_varkw or "task_id" in params:
            kwargs["task_id"] = task_id
        if accepts_varkw or "on_update" in params:
            kwargs["on_update"] = on_update
    except (TypeError, ValueError):
        kwargs = {"timeout": timeout}
    return await protocol.execute(instance, payload, **kwargs)


class Scheduler:
    """Core task scheduler - runs asynchronously."""

    def __init__(
        self,
        queue_manager: "QueueManager",
        instance_pool: "InstancePool",
        config: "CenterConfig",
    ):
        self.queue = queue_manager
        self.pool = instance_pool
        self.config = config
        self._running = False
        self._task: asyncio.Task | None = None
        self._cleanup_task: asyncio.Task | None = None
        self._running_tasks: dict[str, Task] = {}
        self._execution_tasks: dict[str, asyncio.Task] = {}
        self._failed_tasks: dict[str, Task] = {}
        self._task_futures: dict[str, asyncio.Future] = {}
        self._cancelled_ids: set[str] = set()
        self._lock = asyncio.Lock()
        self._wakeup: asyncio.Event | None = None
        self._on_change_callbacks: list = []
        self._retention_seconds: int = getattr(
            config, "task_retention_seconds", settings.task_retention_seconds
        )
        self._cleanup_interval_seconds: int = getattr(
            config, "task_cleanup_interval_seconds", settings.task_cleanup_interval_seconds
        )

    def add_change_callback(self, callback) -> None:
        """Register a callback for state changes."""
        self._on_change_callbacks.append(callback)

    def _notify_change(self) -> None:
        """Notify all callbacks of state change."""
        for callback in self._on_change_callbacks:
            try:
                callback()
            except Exception:
                pass

    def notify_wakeup(self) -> None:
        """Wake the scheduler dispatch loop immediately."""
        if self._wakeup is not None:
            self._wakeup.set()

    def update_config(self, new_config: "CenterConfig") -> None:
        """Apply updated runtime configuration, including artifact cleanup loop."""
        self.config = new_config
        new_retention = getattr(new_config, "task_retention_seconds", settings.task_retention_seconds)
        new_interval = getattr(
            new_config, "task_cleanup_interval_seconds", settings.task_cleanup_interval_seconds
        )
        retention_changed = new_retention != self._retention_seconds
        interval_changed = new_interval != self._cleanup_interval_seconds
        self._retention_seconds = new_retention
        self._cleanup_interval_seconds = new_interval

        if self._running and (retention_changed or interval_changed):
            if self._cleanup_task is not None:
                self._cleanup_task.cancel()
                self._cleanup_task = None
            if self._retention_seconds > 0:
                self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    def is_healthy(self) -> bool:
        if not self._running:
            return False
        if self._task is None or self._task.done():
            return False
        return True

    async def start(self) -> None:
        """Start the scheduler loop."""
        if self._running:
            return
        self._running = True
        self._wakeup = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop())
        if self._retention_seconds > 0:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())
        logger.info("Scheduler started")

    async def stop(self) -> None:
        """Stop the scheduler."""
        self._running = False
        self.notify_wakeup()
        if self._task:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._cleanup_task:
            self._cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._cleanup_task
            self._cleanup_task = None

        pending_execs = list(self._execution_tasks.values())
        for exec_task in pending_execs:
            exec_task.cancel()
        if pending_execs:
            await asyncio.gather(*pending_execs, return_exceptions=True)
        self._execution_tasks.clear()

        async with self._lock:
            for future in self._task_futures.values():
                if not future.done():
                    future.set_result(None)

        logger.info("Scheduler stopped")

    async def _run_loop(self) -> None:
        """Main scheduler loop."""
        while self._running:
            try:
                await self._dispatch_pending_tasks()
                await self._check_timeouts()
                if self._wakeup is not None:
                    try:
                        await asyncio.wait_for(self._wakeup.wait(), timeout=0.5)
                    except asyncio.TimeoutError:
                        pass
                    self._wakeup.clear()
                else:
                    await asyncio.sleep(0.5)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Scheduler error: {e}")
                await asyncio.sleep(1)

    async def _cleanup_loop(self) -> None:
        """Periodic cleanup loop for expired terminal task artifacts."""
        while self._running:
            try:
                await asyncio.sleep(max(1, self._cleanup_interval_seconds))
                await self.cleanup_expired_tasks()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Task cleanup loop error: {e}")

    async def cleanup_expired_tasks(self) -> int:
        """Remove expired task directories and mark their DB records expired."""
        if self._retention_seconds <= 0:
            return 0
        cutoff = to_utc_iso(utc_now() - timedelta(seconds=self._retention_seconds))
        if cutoff is None:
            return 0
        expired_ids = await database.expire_tasks_before(cutoff)
        if not expired_ids:
            return 0

        async with self._lock:
            for task_id in expired_ids:
                self._failed_tasks.pop(task_id, None)
                self._cancelled_ids.discard(task_id)

        for task_id in expired_ids:
            await asyncio.to_thread(task_store.cleanup_task_dir, task_id)
        logger.info(f"Cleaned {len(expired_ids)} expired tasks")
        return len(expired_ids)

    async def _dispatch_pending_tasks(self) -> None:
        """Dispatch pending tasks to available instances (supports pinned targets without head-of-line blocking)."""
        while self.queue.size():
            queued = self.queue.get_all()
            if not queued:
                break

            dispatched_or_removed = False
            for task in queued:
                if task.target_instance_id:
                    if self.pool.get_instance(task.target_instance_id) is None:
                        if self.queue.remove(task.id):
                            await self._handle_task_failure(
                                task,
                                f"Target instance '{task.target_instance_id}' not found",
                                retryable=False,
                            )
                            dispatched_or_removed = True
                        continue

                    target_inst = self.pool.get_available_instance_by_id(task.target_instance_id)
                    if target_inst is None:
                        continue
                    if self.queue.remove(task.id):
                        await self._dispatch_task(task, target_inst.id)
                        dispatched_or_removed = True
                        break
                else:
                    instance = self.pool.get_available_instance(self.config.schedule_strategy)
                    if instance is None:
                        continue
                    if self.queue.remove(task.id):
                        await self._dispatch_task(task, instance.id)
                        dispatched_or_removed = True
                        break

            if not dispatched_or_removed:
                break

    async def _dispatch_task(self, task: Task, instance_id: str) -> None:
        """Dispatch a single task to an instance."""
        instance = self.pool.get_instance(instance_id)
        if not instance:
            self.queue.enqueue(task)
            return

        effective_backend = resolve_backend(task.payload or {}, instance)
        if effective_backend is not None:
            task.backend = effective_backend
        elif not task.backend:
            task.backend = "auto"

        task.status = TaskStatus.RUNNING
        task.started_at = utc_now()
        task.instance_id = instance_id

        self.pool.assign_task(instance_id, task.id)

        async with self._lock:
            self._running_tasks[task.id] = task

        # Update database: PENDING → RUNNING
        try:
            await database.update_task_status(
                task.id,
                TaskStatus.RUNNING.value,
                started_at=to_utc_iso(task.started_at),
                instance_id=instance_id,
                instance_name=instance.name,
                request_url=task.request_url,
                backend=task.backend,
            )
        except Exception as e:
            logger.error(f"Failed to update task status in database: {e}")

        exec_task = asyncio.create_task(self._execute_task(task, instance_id))
        self._execution_tasks[task.id] = exec_task

    async def _execute_task(self, task: Task, instance_id: str) -> None:
        """Execute task on instance."""
        instance = self.pool.get_instance(instance_id)
        if not instance:
            self._execution_tasks.pop(task.id, None)
            await self._handle_task_failure(task, "Instance not found")
            return

        async def _on_upstream_update(
            *,
            upstream_task_id: str | None = None,
            backend: str | None = None,
            file_names: list[str] | None = None,
        ) -> None:
            if task.id in self._cancelled_ids or task.status != TaskStatus.RUNNING:
                return
            updates: dict[str, Any] = {}
            if upstream_task_id and upstream_task_id != task.upstream_task_id:
                task.upstream_task_id = upstream_task_id
                updates["upstream_task_id"] = upstream_task_id
            if backend and backend != task.backend:
                task.backend = backend
                updates["backend"] = backend
            if file_names and file_names != task.file_names:
                task.file_names = list(file_names)
                updates["file_names"] = task.file_names
            if updates:
                try:
                    await database.update_task_status(
                        task.id, TaskStatus.RUNNING.value, **updates
                    )
                except Exception as exc:
                    logger.error(f"Failed to update running metadata for {task.id}: {exc}")

        try:
            try:
                proto_name = resolve_upstream_protocol_name(
                    instance.protocol, is_async=task.is_async
                )
                protocol = get_protocol(proto_name)
                result = await asyncio.wait_for(
                    _call_protocol_execute(
                        protocol,
                        instance,
                        task.payload,
                        timeout=self.config.task_timeout,
                        task_id=task.id,
                        on_update=_on_upstream_update,
                    ),
                    timeout=self.config.task_timeout,
                )
            finally:
                # Release this attempt before a retry can acquire the same task ID.
                self._release_instance(instance_id, task.id)
                self._execution_tasks.pop(task.id, None)
                self.notify_wakeup()

            if task.id in self._cancelled_ids or task.status == TaskStatus.CANCELLED:
                return
            await self._handle_task_success(task, result)
        except asyncio.CancelledError:
            return
        except NonRetryableUpstreamError as e:
            if task.id in self._cancelled_ids or task.status == TaskStatus.CANCELLED:
                return
            await self._handle_task_failure(task, str(e), retryable=False)
        except asyncio.TimeoutError:
            if task.id in self._cancelled_ids or task.status == TaskStatus.CANCELLED:
                return
            await self._handle_task_timeout(task)
        except Exception as e:
            if task.id in self._cancelled_ids or task.status == TaskStatus.CANCELLED:
                return
            await self._handle_task_failure(task, str(e), retryable=True)

    async def _handle_task_success(self, task: Task, result: UpstreamResult | dict) -> None:
        """Handle successful task completion."""
        if task.id in self._cancelled_ids or task.status == TaskStatus.CANCELLED:
            return

        completed_at = utc_now()
        duration = None
        if task.started_at:
            duration = (completed_at - task.started_at).total_seconds()

        if isinstance(result, UpstreamResult):
            task.result = None
            task.result_path = result.result_path
            task.result_content_type = result.content_type
            task.result_size = result.size
            task.result_has_backend = result.has_backend
            task.version = result.version
            if result.backend:
                task.backend = result.backend
            if result.file_names:
                task.file_names = list(result.file_names)
            if result.upstream_task_id:
                task.upstream_task_id = result.upstream_task_id

            db_kwargs: dict[str, Any] = {
                "completed_at": to_utc_iso(completed_at),
                "duration": duration,
                "backend": task.backend,
                "version": task.version,
                "file_names": task.file_names,
                "upstream_task_id": task.upstream_task_id,
                "result_path": task.result_path,
                "result_content_type": task.result_content_type,
                "result_size": task.result_size,
            }
        else:
            task.result = result
            if isinstance(result, dict):
                if result.get("backend"):
                    task.backend = result["backend"]
                if result.get("version"):
                    task.version = result["version"]
                if isinstance(result.get("results"), dict) and result["results"]:
                    task.file_names = list(result["results"].keys())
            db_kwargs = {
                "completed_at": to_utc_iso(completed_at),
                "duration": duration,
                "result": result,
            }

        task.status = TaskStatus.COMPLETED
        task.completed_at = completed_at

        # Persist to DB before dropping from _running_tasks to avoid a status gap.
        try:
            await database.update_task_status(
                task.id,
                TaskStatus.COMPLETED.value,
                **db_kwargs,
            )
        except Exception as e:
            logger.error(f"Failed to update task status in database: {e}")

        async with self._lock:
            self._running_tasks.pop(task.id, None)
            if task.id in self._task_futures and not self._task_futures[task.id].done():
                self._task_futures[task.id].set_result(task)

        if isinstance(result, UpstreamResult):
            await asyncio.to_thread(task_store.cleanup_uploads, task.id)

        logger.info(f"Task {task.id} completed successfully")

    async def _handle_task_failure(
        self, task: Task, error: str, *, retryable: bool = True
    ) -> None:
        """Handle task failure."""
        if task.id in self._cancelled_ids or task.status == TaskStatus.CANCELLED:
            return

        task.error = error

        if retryable and task.retry_count < self.config.max_retries:
            async with self._lock:
                self._running_tasks.pop(task.id, None)
            task.retry_count += 1
            task.status = TaskStatus.PENDING
            task.started_at = None
            task.instance_id = None
            task.upstream_task_id = None
            task.backend = (task.payload or {}).get("backend") or "auto"

            # Persist PENDING state immediately before retry delay sleep.
            try:
                await database.update_task_status(
                    task.id,
                    TaskStatus.PENDING.value,
                    started_at=None,
                    instance_id=None,
                    instance_name=None,
                    upstream_task_id=None,
                    backend=task.backend,
                    error=error,
                    retry_count=task.retry_count,
                )
            except Exception as e:
                logger.error(f"Failed to update task status in database: {e}")

            await asyncio.sleep(self.config.retry_delay)
            if task.id in self._cancelled_ids or task.status == TaskStatus.CANCELLED:
                return

            self.queue.enqueue(task)
            self.notify_wakeup()
            logger.info(f"Task {task.id} requeued (retry {task.retry_count})")
        else:
            if task.instance_id:
                self.pool.increment_failed_tasks(task.instance_id)
            task.status = TaskStatus.FAILED
            task.completed_at = utc_now()

            duration = None
            if task.started_at:
                duration = (task.completed_at - task.started_at).total_seconds()

            try:
                await database.update_task_status(
                    task.id,
                    TaskStatus.FAILED.value,
                    completed_at=to_utc_iso(task.completed_at),
                    error=error,
                    retry_count=task.retry_count,
                    duration=duration,
                )
            except Exception as e:
                logger.error(f"Failed to update task status in database: {e}")

            async with self._lock:
                self._running_tasks.pop(task.id, None)
                self._failed_tasks[task.id] = task
                if task.id in self._task_futures and not self._task_futures[task.id].done():
                    self._task_futures[task.id].set_result(task)

            self._notify_change()
            logger.error(f"Task {task.id} failed: {error}")

    async def _handle_task_timeout(self, task: Task) -> None:
        """Handle task timeout."""
        if task.id in self._cancelled_ids or task.status == TaskStatus.CANCELLED:
            return

        task.error = "Task execution timeout"

        if task.retry_count < self.config.max_retries:
            async with self._lock:
                self._running_tasks.pop(task.id, None)
            task.retry_count += 1
            task.status = TaskStatus.PENDING
            task.started_at = None
            task.instance_id = None
            task.upstream_task_id = None
            task.backend = (task.payload or {}).get("backend") or "auto"

            try:
                await database.update_task_status(
                    task.id,
                    TaskStatus.PENDING.value,
                    started_at=None,
                    instance_id=None,
                    instance_name=None,
                    upstream_task_id=None,
                    backend=task.backend,
                    error=task.error,
                    retry_count=task.retry_count,
                )
            except Exception as e:
                logger.error(f"Failed to update task status in database: {e}")

            await asyncio.sleep(self.config.retry_delay)
            if task.id in self._cancelled_ids or task.status == TaskStatus.CANCELLED:
                return

            self.queue.enqueue(task)
            self.notify_wakeup()
            logger.info(f"Task {task.id} requeued after timeout (retry {task.retry_count})")
        else:
            if task.instance_id:
                self.pool.increment_failed_tasks(task.instance_id)
            task.status = TaskStatus.TIMEOUT
            task.completed_at = utc_now()

            duration = None
            if task.started_at:
                duration = (task.completed_at - task.started_at).total_seconds()

            try:
                await database.update_task_status(
                    task.id,
                    TaskStatus.TIMEOUT.value,
                    completed_at=to_utc_iso(task.completed_at),
                    error=task.error,
                    retry_count=task.retry_count,
                    duration=duration,
                )
            except Exception as e:
                logger.error(f"Failed to update task status in database: {e}")

            async with self._lock:
                self._running_tasks.pop(task.id, None)
                self._failed_tasks[task.id] = task
                if task.id in self._task_futures and not self._task_futures[task.id].done():
                    self._task_futures[task.id].set_result(task)

            self._notify_change()
            logger.error(f"Task {task.id} timed out")

    def _release_instance(self, instance_id: str, task_id: str) -> None:
        """Release instance after task completion."""
        self.pool.release_task(instance_id, task_id)

    async def _check_timeouts(self) -> None:
        """Check for queue timeouts."""
        now = utc_now()
        queue_tasks = self.queue.get_all()

        for task in queue_tasks:
            elapsed = (now - task.created_at).total_seconds()
            if elapsed > self.config.queue_timeout:
                if not self.queue.remove(task.id):
                    continue
                task.status = TaskStatus.TIMEOUT
                task.error = "Queue timeout"
                task.completed_at = now
                try:
                    await database.update_task_status(
                        task.id,
                        TaskStatus.TIMEOUT.value,
                        completed_at=to_utc_iso(task.completed_at),
                        error=task.error,
                    )
                except Exception as e:
                    logger.error(f"Failed to persist queue timeout: {e}")
                async with self._lock:
                    if task.id in self._task_futures and not self._task_futures[task.id].done():
                        self._task_futures[task.id].set_result(task)
                await asyncio.to_thread(task_store.cleanup_uploads, task.id)
                logger.warning(f"Task {task.id} timed out in queue")

    def pre_register_task_future(self, task_id: str) -> None:
        """Pre-register a future for a task before enqueueing."""
        if task_id not in self._task_futures:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = asyncio.get_event_loop()
            self._task_futures[task_id] = loop.create_future()

    async def wait_for_task(self, task_id: str) -> Task | None:
        """Wait for task to complete and return result."""
        async with self._lock:
            if task_id in self._task_futures and self._task_futures[task_id].done():
                future = self._task_futures.pop(task_id)
                return future.result()

            if task_id in self._running_tasks:
                task = self._running_tasks[task_id]
            else:
                task = self.queue.get(task_id)

            if not task:
                if task_id not in self._task_futures:
                    return None
            elif task.status in [
                TaskStatus.COMPLETED, TaskStatus.FAILED,
                TaskStatus.TIMEOUT, TaskStatus.CANCELLED,
            ]:
                return task

            if task_id not in self._task_futures:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    loop = asyncio.get_event_loop()
                self._task_futures[task_id] = loop.create_future()

        try:
            result = await self._task_futures[task_id]
            return result
        finally:
            async with self._lock:
                self._task_futures.pop(task_id, None)

    def get_running_task(self, task_id: str) -> Task | None:
        """Get a running task by ID."""
        return self._running_tasks.get(task_id)

    def get_all_running_tasks(self) -> list[Task]:
        """Get all running tasks."""
        return list(self._running_tasks.values())

    async def cancel_task(self, task_id: str) -> bool:
        """Cancel a queued, running, or retry-waiting task."""
        self._cancelled_ids.add(task_id)

        queued_task = self.queue.get(task_id)
        if queued_task and self.queue.remove(task_id):
            queued_task.status = TaskStatus.CANCELLED
            queued_task.completed_at = utc_now()
            queued_task.error = "Task cancelled"
            await database.update_task_status(
                task_id,
                TaskStatus.CANCELLED.value,
                completed_at=to_utc_iso(queued_task.completed_at),
                error=queued_task.error,
            )
            async with self._lock:
                if task_id in self._task_futures and not self._task_futures[task_id].done():
                    self._task_futures[task_id].set_result(queued_task)
            await asyncio.to_thread(task_store.cleanup_task_dir, task_id)
            return True

        exec_task: asyncio.Task | None = None
        cancelled_task: Task | None = None
        async with self._lock:
            if task_id in self._running_tasks:
                cancelled_task = self._running_tasks.pop(task_id)
            exec_task = self._execution_tasks.pop(task_id, None)
            if cancelled_task is not None:
                cancelled_task.status = TaskStatus.CANCELLED
                cancelled_task.completed_at = utc_now()
                cancelled_task.error = "Task cancelled"
                if task_id in self._task_futures and not self._task_futures[task_id].done():
                    self._task_futures[task_id].set_result(cancelled_task)
            elif exec_task is not None:
                if task_id in self._task_futures and not self._task_futures[task_id].done():
                    fallback = Task(id=task_id, status=TaskStatus.CANCELLED, error="Task cancelled")
                    fallback.completed_at = utc_now()
                    self._task_futures[task_id].set_result(fallback)

        if cancelled_task is not None or exec_task is not None:
            completed_iso = to_utc_iso(
                cancelled_task.completed_at if cancelled_task else utc_now()
            )
            await database.update_task_status(
                task_id,
                TaskStatus.CANCELLED.value,
                completed_at=completed_iso,
                error="Task cancelled",
            )
            if exec_task is not None and not exec_task.done():
                exec_task.cancel()
            await asyncio.to_thread(task_store.cleanup_task_dir, task_id)
            return True

        self._cancelled_ids.discard(task_id)
        return False

    def get_all_failed_tasks(self) -> list[Task]:
        """Get all failed tasks."""
        return list(self._failed_tasks.values())

    async def retry_failed_task(self, task_id: str) -> bool:
        """Retry a single failed task."""
        async with self._lock:
            task = self._failed_tasks.get(task_id)
        if not task:
            return False

        uploads = (task.payload or {}).get("uploads")
        if uploads and not task_store.uploads_exist(uploads):
            return False

        async with self._lock:
            task = self._failed_tasks.pop(task_id, None)
            self._cancelled_ids.discard(task_id)
        if not task:
            return False

        task.status = TaskStatus.PENDING
        task.error = None
        task.retry_count = 0
        task.started_at = None
        task.completed_at = None
        task.instance_id = None
        task.upstream_task_id = None
        task.backend = (task.payload or {}).get("backend") or "auto"
        self.queue.enqueue(task)
        self.notify_wakeup()

        try:
            await database.update_task_status(
                task.id,
                TaskStatus.PENDING.value,
                started_at=None,
                completed_at=None,
                instance_id=None,
                instance_name=None,
                upstream_task_id=None,
                backend=task.backend,
                error=None,
                retry_count=0,
            )
        except Exception as e:
            logger.error(f"Failed to update task status in database: {e}")

        self._notify_change()
        logger.info(f"Task {task_id} manually retried")
        return True

    async def retry_all_failed_tasks(self) -> int:
        """Retry all failed tasks. Returns count of retried tasks."""
        async with self._lock:
            tasks = list(self._failed_tasks.values())

        count = 0
        for task in tasks:
            uploads = (task.payload or {}).get("uploads")
            if uploads and not task_store.uploads_exist(uploads):
                continue
            async with self._lock:
                popped = self._failed_tasks.pop(task.id, None)
                self._cancelled_ids.discard(task.id)
            if not popped:
                continue

            task.status = TaskStatus.PENDING
            task.error = None
            task.retry_count = 0
            task.started_at = None
            task.completed_at = None
            task.instance_id = None
            task.upstream_task_id = None
            task.backend = (task.payload or {}).get("backend") or "auto"
            self.queue.enqueue(task)

            try:
                await database.update_task_status(
                    task.id,
                    TaskStatus.PENDING.value,
                    started_at=None,
                    completed_at=None,
                    instance_id=None,
                    instance_name=None,
                    upstream_task_id=None,
                    backend=task.backend,
                    error=None,
                    retry_count=0,
                )
            except Exception as e:
                logger.error(f"Failed to update task status in database: {e}")

            count += 1
        if count > 0:
            self.notify_wakeup()
            self._notify_change()
        logger.info(f"Retried {count} failed tasks")
        return count
