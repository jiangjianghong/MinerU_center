# app/services/upstream/async_gateway.py
from typing import Any
from ...models.instance import MinerUInstance
from .base import UpstreamProtocol


class AsyncGatewayProtocol(UpstreamProtocol):
    async def execute(self, instance: MinerUInstance, payload: dict[str, Any],
                      *, timeout: int) -> dict[str, Any]:
        raise NotImplementedError  # Task 5

    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        return True
