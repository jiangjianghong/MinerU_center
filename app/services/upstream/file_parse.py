# app/services/upstream/file_parse.py
from contextlib import ExitStack
import json
from typing import Any, Awaitable, Callable

import httpx

from ...models.instance import MinerUInstance
from .base import UpstreamProtocol
from .common import (
    NonRetryableUpstreamError,
    UpstreamResult,
    build_form_dict,
    open_upload_files,
    read_error_message,
    resolve_backend,
    save_upstream_response,
    sync_timeout,
    to_bool,
)
from .http_client import borrow_client


class FileParseProtocol(UpstreamProtocol):
    """同步 MinerU /file_parse 协议。"""

    def __init__(self, transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None):
        self._transport = transport

    async def execute(
        self,
        instance: MinerUInstance,
        payload: dict[str, Any],
        *,
        timeout: int,
        task_id: str | None = None,
        on_update: Callable[..., Awaitable[None]] | None = None,
    ) -> UpstreamResult | dict[str, Any]:
        base = instance.url.rstrip("/")
        data = build_form_dict(payload, instance, allowed_fields=None, include_model=False)
        response_format_zip = to_bool(payload.get("response_format_zip", False))
        known_backend = resolve_backend(payload, instance)
        known_file_names: list[str] | None = None
        if payload.get("uploads"):
            known_file_names = [item["stem"] for item in payload["uploads"] if item.get("stem")]

        async with borrow_client(self._transport) as client:
            with ExitStack() as stack:
                files = open_upload_files(payload, stack)
                async with client.stream(
                    "POST",
                    f"{base}/file_parse",
                    files=files,
                    data=data,
                    timeout=sync_timeout(timeout),
                ) as resp:
                    if resp.status_code == 409:
                        msg = await read_error_message(resp, "Upstream task failed")
                        raise RuntimeError(msg)
                    if 400 <= resp.status_code < 500 and resp.status_code not in (408, 429):
                        msg = await read_error_message(resp, f"HTTP {resp.status_code}")
                        raise NonRetryableUpstreamError(msg)
                    resp.raise_for_status()

                    if task_id is not None:
                        return await save_upstream_response(
                            resp,
                            task_id,
                            response_format_zip=response_format_zip,
                            known_backend=known_backend,
                            known_file_names=known_file_names,
                        )

                    raw = await resp.aread()
                    ct = (resp.headers.get("content-type") or "").lower()
                    if "zip" in ct or (response_format_zip and "json" not in ct):
                        return {"zip_bytes": raw, "backend": known_backend, "file_names": known_file_names}
                    return json.loads(raw.decode("utf-8"))

    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        try:
            async with borrow_client(self._transport) as client:
                resp = await client.get(
                    f"{instance.url.rstrip('/')}/openapi.json",
                    timeout=timeout,
                )
                return resp.status_code == 200
        except Exception:
            return False
