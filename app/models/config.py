from enum import Enum

from pydantic import BaseModel, Field

from ..config import settings


class ScheduleStrategy(str, Enum):
    """任务分发策略"""
    LEAST_LOADED = "least_loaded"   # 负载优先（占用率最低）
    FILL_FIRST = "fill_first"       # 填满优先（高优先级先填满）
    ROUND_ROBIN = "round_robin"     # 轮询（按优先级降序成环）


class CenterConfig(BaseModel):
    # Timeout management
    task_timeout: int = Field(default=300, ge=10, description="Task timeout in seconds")
    queue_timeout: int = Field(default=600, ge=60, description="Queue timeout in seconds")

    # Queue management
    max_queue_size: int = Field(default=100, ge=1, description="Maximum queue length")
    enable_priority: bool = Field(default=True, description="Enable priority scheduling")

    # Retry strategy
    max_retries: int = Field(default=3, ge=0, description="Maximum retry attempts")
    retry_delay: int = Field(default=5, ge=1, description="Retry delay in seconds")

    # Instance management
    health_check_interval: int = Field(default=30, ge=5, description="Health check interval in seconds")
    instance_timeout: int = Field(default=10, ge=1, description="Instance request timeout in seconds")

    # Scheduling
    schedule_strategy: str = Field(default=ScheduleStrategy.LEAST_LOADED.value,
                                   description="Task dispatch strategy")

    # Upload & artifact retention
    max_upload_bytes: int = Field(
        default_factory=lambda: settings.max_upload_bytes,
        ge=0,
        description="Maximum single task upload size in bytes (0 for unlimited)",
    )
    task_retention_seconds: int = Field(
        default_factory=lambda: settings.task_retention_seconds,
        ge=0,
        description="Seconds to retain terminal task artifacts (0 to disable auto cleanup)",
    )
    task_cleanup_interval_seconds: int = Field(
        default_factory=lambda: settings.task_cleanup_interval_seconds,
        ge=10,
        description="Artifact cleanup interval in seconds",
    )


class ConfigUpdate(BaseModel):
    task_timeout: int | None = Field(default=None, ge=10)
    queue_timeout: int | None = Field(default=None, ge=60)
    max_queue_size: int | None = Field(default=None, ge=1)
    enable_priority: bool | None = None
    max_retries: int | None = Field(default=None, ge=0)
    retry_delay: int | None = Field(default=None, ge=1)
    health_check_interval: int | None = Field(default=None, ge=5)
    instance_timeout: int | None = Field(default=None, ge=1)
    schedule_strategy: str | None = None
    max_upload_bytes: int | None = Field(default=None, ge=0)
    task_retention_seconds: int | None = Field(default=None, ge=0)
    task_cleanup_interval_seconds: int | None = Field(default=None, ge=10)
