# app/services/upstream/base.py
from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable

from ...models.instance import MinerUInstance
from .common import UpstreamResult


class UpstreamProtocol(ABC):
    """上游调用协议抽象。execute 内部完成全部交互并返回最终结果或磁盘产物描述。"""

    @abstractmethod
    async def execute(
        self,
        instance: MinerUInstance,
        payload: dict[str, Any],
        *,
        timeout: int,
        task_id: str | None = None,
        on_update: Callable[..., Awaitable[None]] | None = None,
    ) -> UpstreamResult | dict[str, Any]:
        """提交（含轮询/取结果）。成功返回 UpstreamResult 或上游结果字典；失败抛异常。"""

    @abstractmethod
    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        ...
