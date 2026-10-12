# app/services/upstream/base.py
from abc import ABC, abstractmethod
from typing import Any

from ...models.instance import MinerUInstance


class UpstreamProtocol(ABC):
    """上游调用协议抽象。execute 内部完成全部交互并返回最终结果字典。"""

    @abstractmethod
    async def execute(self, instance: MinerUInstance, payload: dict[str, Any],
                      *, timeout: int) -> dict[str, Any]:
        """提交（含轮询/取结果）。成功返回上游结果字典；失败抛异常。"""

    @abstractmethod
    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        ...
