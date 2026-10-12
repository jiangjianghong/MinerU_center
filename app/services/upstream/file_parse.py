# app/services/upstream/file_parse.py
import asyncio
import base64
from typing import Any

import httpx

from ...models.instance import MinerUInstance
from .base import UpstreamProtocol


class FileParseProtocol(UpstreamProtocol):
    """同步 MinerU /file_parse 协议（原 MinerUClient 行为）。"""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport  # 测试注入

    async def execute(self, instance: MinerUInstance, payload: dict[str, Any],
                      *, timeout: int) -> dict[str, Any]:
        payload = dict(payload)
        if (payload.get("backend") in (None, "", "auto")) and instance.backend:
            payload["backend"] = instance.backend

        file_base64 = payload.get("file_base64", "")
        file_name = payload.get("file_name", "document.pdf")
        file_content = await asyncio.to_thread(base64.b64decode, file_base64)

        data = {k: v for k, v in payload.items() if k not in {"file_base64", "file_name"}}

        async with httpx.AsyncClient(timeout=timeout + 10, transport=self._transport) as client:
            resp = await client.post(
                f"{instance.url.rstrip('/')}/file_parse",
                files={"files": (file_name, file_content, "application/pdf")},
                data=data,
            )
            resp.raise_for_status()
            return resp.json()

    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        try:
            async with httpx.AsyncClient(timeout=timeout, transport=self._transport) as client:
                resp = await client.get(f"{instance.url.rstrip('/')}/openapi.json")
                return resp.status_code == 200
        except Exception:
            return False
