from enum import Enum
from datetime import datetime
from typing import Annotated
from pydantic import BaseModel, Field, StringConstraints
import uuid


class InstanceStatus(str, Enum):
    IDLE = "idle"
    BUSY = "busy"
    OFFLINE = "offline"
    ERROR = "error"
    DISABLED = "disabled"


class BackendType(str, Enum):
    """MinerU backend types"""
    AUTO = "auto"
    PIPELINE = "pipeline"
    VLM_ENGINE = "vlm-engine"
    HYBRID_ENGINE = "hybrid-engine"
    VLM_HTTP_CLIENT = "vlm-http-client"
    HYBRID_HTTP_CLIENT = "hybrid-http-client"


class ProtocolType(str, Enum):
    """上游调用协议"""
    MINERU_ASYNC = "mineru_async"    # MinerU 3.x 官方异步 /tasks
    FILE_PARSE = "file_parse"        # 同步 /file_parse
    ASYNC_GATEWAY = "async_gateway"  # 异步网关：提交→轮询→取结果


BackendName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class MinerUInstance(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    url: str
    status: InstanceStatus = InstanceStatus.OFFLINE
    current_task_id: str | None = None
    total_tasks: int = 0
    failed_tasks: int = 0
    last_heartbeat: datetime | None = None
    enabled: bool = True
    backend: BackendName = BackendType.AUTO.value
    protocol: str = ProtocolType.MINERU_ASYNC.value
    api_key: str | None = None
    model: str | None = None
    poll_interval: int = Field(default=3, ge=1, le=60)
    max_concurrency: int = Field(default=1, ge=1, le=1000)
    schedule_priority: int = Field(default=0, ge=0)
    active_task_ids: set[str] = Field(default_factory=set)

    @property
    def active_task_count(self) -> int:
        return len(self.active_task_ids)

    class Config:
        use_enum_values = True
        validate_assignment = True


class InstanceCreate(BaseModel):
    name: str
    url: str
    backend: BackendName = BackendType.AUTO.value
    protocol: str = ProtocolType.MINERU_ASYNC.value
    api_key: str | None = None
    model: str | None = None
    poll_interval: int = Field(default=3, ge=1, le=60)
    max_concurrency: int = Field(default=1, ge=1, le=1000)
    schedule_priority: int = Field(default=0, ge=0)


class InstanceUpdate(BaseModel):
    name: str | None = None
    url: str | None = None
    backend: BackendName | None = None
    protocol: str | None = None
    api_key: str | None = None
    model: str | None = None
    poll_interval: int | None = Field(default=None, ge=1, le=60)
    max_concurrency: int | None = Field(default=None, ge=1, le=1000)
    schedule_priority: int | None = Field(default=None, ge=0)


class InstanceResponse(BaseModel):
    id: str
    name: str
    url: str
    status: str
    current_task_id: str | None
    total_tasks: int
    failed_tasks: int
    last_heartbeat: datetime | None
    enabled: bool
    backend: str
    protocol: str
    api_key: str | None
    model: str | None
    poll_interval: int
    max_concurrency: int
    schedule_priority: int
    active_task_count: int
