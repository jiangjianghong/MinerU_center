import asyncio
import threading
from typing import Callable

from ..models.instance import MinerUInstance, InstanceStatus
from ..utils.time import utc_now
from .scheduling import select_instance
from .upstream import get_shared_client


class InstancePool:
    """MinerU instance pool manager."""

    def __init__(self, health_check_timeout: int = 10):
        self._instances: dict[str, MinerUInstance] = {}
        self._lock = threading.Lock()
        self._health_check_timeout = health_check_timeout
        self._on_change_callbacks: list[Callable] = []
        self._rr_cursor = 0

    def add_change_callback(self, callback: Callable) -> None:
        """Add a callback to be called when pool changes."""
        self._on_change_callbacks.append(callback)

    def _notify_change(self) -> None:
        """Notify all callbacks of pool change."""
        for callback in self._on_change_callbacks:
            try:
                callback()
            except Exception:
                pass

    def add_instance(self, url: str, name: str, backend: str = "auto",
                     protocol: str = "mineru_async", api_key: str | None = None,
                     model: str | None = None, poll_interval: int = 3,
                     max_concurrency: int = 1, schedule_priority: int = 0) -> MinerUInstance:
        """Add a new instance to the pool."""
        instance = MinerUInstance(
            name=name, url=url.rstrip("/"), backend=backend,
            protocol=protocol, api_key=api_key, model=model, poll_interval=poll_interval,
            max_concurrency=max_concurrency, schedule_priority=schedule_priority,
        )
        with self._lock:
            self._instances[instance.id] = instance
            self._notify_change()
        return instance

    def remove_instance(self, instance_id: str) -> bool:
        """Remove instance from pool."""
        with self._lock:
            if instance_id in self._instances:
                del self._instances[instance_id]
                self._notify_change()
                return True
            return False

    def update_instance(self, instance_id: str, name: str | None = None,
                        url: str | None = None, backend: str | None = None,
                        protocol: str | None = None, api_key: str | None = None,
                        model: str | None = None, poll_interval: int | None = None,
                        max_concurrency: int | None = None,
                        schedule_priority: int | None = None) -> MinerUInstance | None:
        """Update instance configuration."""
        with self._lock:
            if instance_id not in self._instances:
                return None
            instance = self._instances[instance_id]
            if name is not None:
                instance.name = name
            if url is not None:
                instance.url = url.rstrip("/")
            if backend is not None:
                instance.backend = backend
            if protocol is not None:
                instance.protocol = protocol
            if api_key is not None:
                instance.api_key = api_key
            if model is not None:
                instance.model = model
            if poll_interval is not None:
                instance.poll_interval = poll_interval
            if max_concurrency is not None:
                instance.max_concurrency = max_concurrency
            if schedule_priority is not None:
                instance.schedule_priority = schedule_priority
            self._notify_change()
            return instance

    def get_instance(self, instance_id: str) -> MinerUInstance | None:
        """Get instance by ID."""
        with self._lock:
            return self._instances.get(instance_id)

    def get_idle_instance(self) -> MinerUInstance | None:
        """Get first available idle instance."""
        with self._lock:
            for instance in self._instances.values():
                if instance.status == InstanceStatus.IDLE and instance.enabled:
                    return instance
            return None

    def set_status(self, instance_id: str, status: InstanceStatus) -> None:
        """Set instance status."""
        with self._lock:
            if instance_id in self._instances:
                self._instances[instance_id].status = status
                self._notify_change()

    def get_available_instance(self, strategy: str = "least_loaded") -> MinerUInstance | None:
        """Select an enabled, healthy instance with remaining capacity."""
        with self._lock:
            candidates = [
                inst for inst in self._instances.values()
                if inst.enabled and inst.status in (InstanceStatus.IDLE, InstanceStatus.BUSY)
                and inst.active_task_count < inst.max_concurrency
            ]
            selected, self._rr_cursor = select_instance(candidates, strategy, self._rr_cursor)
            return selected

    def get_available_instance_by_id(self, instance_id: str) -> MinerUInstance | None:
        """Return target instance if enabled, healthy, and has remaining capacity."""
        with self._lock:
            inst = self._instances.get(instance_id)
            if (
                inst is not None
                and inst.enabled
                and inst.status in (InstanceStatus.IDLE, InstanceStatus.BUSY)
                and inst.active_task_count < inst.max_concurrency
            ):
                return inst
            return None

    def assign_task(self, instance_id: str, task_id: str) -> None:
        """Reserve a slot before starting an upstream request."""
        with self._lock:
            inst = self._instances.get(instance_id)
            if inst is None or task_id in inst.active_task_ids:
                return
            inst.active_task_ids = inst.active_task_ids | {task_id}
            inst.current_task_id = task_id  # Compatibility for existing consumers.
            inst.status = InstanceStatus.BUSY
            inst.total_tasks += 1
            self._notify_change()

    def release_task(self, instance_id: str, task_id: str) -> None:
        """Release only this task's slot, preserving node availability."""
        with self._lock:
            inst = self._instances.get(instance_id)
            if inst is None:
                return
            inst.active_task_ids = inst.active_task_ids - {task_id}
            inst.current_task_id = min(inst.active_task_ids, default=None)
            if not inst.enabled:
                inst.status = InstanceStatus.DISABLED
            elif inst.status in (InstanceStatus.IDLE, InstanceStatus.BUSY):
                inst.status = InstanceStatus.BUSY if inst.active_task_ids else InstanceStatus.IDLE
            self._notify_change()

    def set_current_task(self, instance_id: str, task_id: str | None) -> None:
        """Set current task for instance."""
        with self._lock:
            if instance_id in self._instances:
                self._instances[instance_id].current_task_id = task_id
                self._notify_change()

    def increment_total_tasks(self, instance_id: str) -> None:
        """Increment total tasks counter."""
        with self._lock:
            if instance_id in self._instances:
                self._instances[instance_id].total_tasks += 1

    def increment_failed_tasks(self, instance_id: str) -> None:
        """Increment failed tasks counter."""
        with self._lock:
            if instance_id in self._instances:
                self._instances[instance_id].failed_tasks += 1

    def update_heartbeat(self, instance_id: str) -> None:
        """Update last heartbeat time."""
        with self._lock:
            if instance_id in self._instances:
                self._instances[instance_id].last_heartbeat = utc_now()

    def enable_instance(self, instance_id: str) -> bool:
        """Enable instance."""
        with self._lock:
            if instance_id in self._instances:
                self._instances[instance_id].enabled = True
                self._instances[instance_id].status = (
                    InstanceStatus.BUSY if self._instances[instance_id].active_task_ids
                    else InstanceStatus.IDLE
                )
                self._notify_change()
                return True
            return False

    def disable_instance(self, instance_id: str) -> bool:
        """Disable instance."""
        with self._lock:
            if instance_id in self._instances:
                instance = self._instances[instance_id]
                instance.enabled = False
                instance.status = InstanceStatus.DISABLED
                self._notify_change()
                return True
            return False

    def get_all(self) -> list[MinerUInstance]:
        """Get all instances."""
        with self._lock:
            return list(self._instances.values())

    async def _check_single_instance(self, instance: MinerUInstance, timeout: int) -> None:
        if not instance.enabled:
            return

        # 异步网关无健康端点且需鉴权，enabled 即视为可用
        if instance.protocol == "async_gateway":
            self.update_heartbeat(instance.id)
            if instance.status in (InstanceStatus.OFFLINE, InstanceStatus.ERROR):
                self.set_status(instance.id, InstanceStatus.BUSY if instance.active_task_ids else InstanceStatus.IDLE)
            return

        headers = {"Authorization": f"Bearer {instance.api_key}"} if instance.api_key else {}
        base = instance.url.rstrip("/")
        try:
            client = get_shared_client()
            if instance.protocol == "file_parse":
                response = await client.get(f"{base}/openapi.json", headers=headers, timeout=timeout)
            else:
                response = await client.get(f"{base}/health", headers=headers, timeout=timeout)
                if response.status_code == 404:
                    response = await client.get(f"{base}/openapi.json", headers=headers, timeout=timeout)

            if response.status_code == 200:
                self.update_heartbeat(instance.id)
                if instance.status in (InstanceStatus.OFFLINE, InstanceStatus.ERROR):
                    self.set_status(instance.id, InstanceStatus.BUSY if instance.active_task_ids else InstanceStatus.IDLE)
            else:
                if not instance.active_task_ids:
                    self.set_status(instance.id, InstanceStatus.ERROR)
        except Exception:
            if not instance.active_task_ids:
                self.set_status(instance.id, InstanceStatus.OFFLINE)

    async def health_check(self, timeout: int | None = None) -> None:
        """Check health of all enabled instances concurrently."""
        timeout = timeout or self._health_check_timeout
        instances = self.get_all()
        tasks = [
            self._check_single_instance(instance, timeout)
            for instance in instances
            if instance.enabled
        ]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
