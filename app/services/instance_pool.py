import threading
from typing import Callable
import httpx

from ..models.instance import MinerUInstance, InstanceStatus
from ..utils.time import utc_now


class InstancePool:
    """MinerU instance pool manager."""

    def __init__(self, health_check_timeout: int = 10):
        self._instances: dict[str, MinerUInstance] = {}
        self._lock = threading.Lock()
        self._health_check_timeout = health_check_timeout
        self._on_change_callbacks: list[Callable] = []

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

    def add_instance(self, url: str, name: str, backend: str = "pipeline",
                     protocol: str = "file_parse", api_key: str | None = None,
                     model: str | None = None, poll_interval: int = 3) -> MinerUInstance:
        """Add a new instance to the pool."""
        instance = MinerUInstance(
            name=name, url=url.rstrip("/"), backend=backend,
            protocol=protocol, api_key=api_key, model=model, poll_interval=poll_interval,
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
                        model: str | None = None, poll_interval: int | None = None) -> MinerUInstance | None:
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

    async def health_check(self, timeout: int | None = None) -> None:
        """Check health of all instances.

        MinerU API doesn't have a /health endpoint, so we use /docs or /openapi.json instead.
        """
        timeout = timeout or self._health_check_timeout
        instances = self.get_all()

        for instance in instances:
            if not instance.enabled:
                continue

            # 异步网关无健康端点且需鉴权，enabled 即视为可用
            if instance.protocol == "async_gateway":
                self.update_heartbeat(instance.id)
                if instance.status in (InstanceStatus.OFFLINE, InstanceStatus.ERROR):
                    self.set_status(instance.id, InstanceStatus.IDLE)
                continue

            try:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    # MinerU uses FastAPI, check /openapi.json for health
                    response = await client.get(f"{instance.url}/openapi.json")
                    if response.status_code == 200:
                        self.update_heartbeat(instance.id)
                        if instance.status == InstanceStatus.OFFLINE:
                            self.set_status(instance.id, InstanceStatus.IDLE)
                    else:
                        if instance.current_task_id is None:
                            self.set_status(instance.id, InstanceStatus.ERROR)
            except Exception:
                if instance.current_task_id is None:
                    self.set_status(instance.id, InstanceStatus.OFFLINE)
