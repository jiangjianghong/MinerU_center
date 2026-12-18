# app/services/upstream/async_gateway.py
import asyncio
import base64
from contextlib import ExitStack
import json
from typing import Any, Awaitable, Callable

import httpx

from ...models.instance import MinerUInstance
from .base import UpstreamProtocol
from .common import (
    NonRetryableUpstreamError,
    TRANSIENT_POLL_STATUS_CODES,
    UpstreamResult,
    build_form_dict,
    extract_error_from_bytes,
    open_upload_files,
    poll_timeout,
    read_error_message,
    resolve_backend,
    resolve_upstream_url,
    result_timeout,
    save_upstream_response,
    submit_timeout,
    to_bool,
)
from .http_client import borrow_client

SUBMIT_PATH = "/v1/doc/tasks"
DONE_STATUSES = frozenset({"completed"})
FAIL_STATUSES = frozenset({"failed"})
_MAX_POLL_TRANSIENT_ERRORS = 3

# 透传给网关的表单字段；bool 字段会做 "true"/"false" -> bool 转换
_BOOL_FIELDS = frozenset({
    "return_md", "return_middle_json", "return_model_output",
    "return_images", "return_content_list", "formula_enable",
    "table_enable", "image_analysis", "response_format_zip",
    "return_original_file", "client_side_output_generation",
})
_PASS_FIELDS = frozenset({
    "lang_list", "parse_method", "effort", "start_page_id",
    "end_page_id", "server_url",
}) | _BOOL_FIELDS


def build_gateway_form(payload: dict[str, Any], instance: MinerUInstance):
    """中心 payload -> (files, data)。保留内存模式兼容单元测试。"""
    file_name = payload.get("file_name", "document.pdf")
    file_bytes = base64.b64decode(payload.get("file_base64", ""))
    files = [("files", (file_name, file_bytes, "application/octet-stream"))]
    data = build_form_dict(
        payload,
        instance,
        allowed_fields=_PASS_FIELDS,
        include_model=True,
        coerce_bool_fields=True,
    )
    return files, data


class AsyncGatewayProtocol(UpstreamProtocol):
    """异步网关协议：提交 -> 轮询 -> 取结果。"""

    def __init__(self, transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None):
        self._transport = transport

    def _headers(self, instance: MinerUInstance) -> dict[str, str]:
        return {"Authorization": f"Bearer {instance.api_key}"} if instance.api_key else {}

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
        headers = self._headers(instance)
        data = build_form_dict(
            payload,
            instance,
            allowed_fields=_PASS_FIELDS,
            include_model=True,
            coerce_bool_fields=True,
        )
        response_format_zip = to_bool(payload.get("response_format_zip", False))
        known_backend = resolve_backend(payload, instance)
        known_file_names: list[str] | None = None
        if payload.get("uploads"):
            known_file_names = [item["stem"] for item in payload["uploads"] if item.get("stem")]

        async with borrow_client(self._transport) as client:
            # ① 提交
            with ExitStack() as stack:
                files = open_upload_files(payload, stack)
                resp = await client.post(
                    f"{base}{SUBMIT_PATH}",
                    files=files,
                    data=data,
                    headers=headers,
                    timeout=submit_timeout(timeout),
                )

            if 400 <= resp.status_code < 500 and resp.status_code not in (408, 429):
                msg = extract_error_from_bytes(resp.content, f"HTTP {resp.status_code}")
                raise NonRetryableUpstreamError(msg)
            resp.raise_for_status()

            submit = resp.json()
            upstream_task_id = submit.get("task_id")
            status_url = resolve_upstream_url(
                base,
                submit.get("status_url"),
                f"{SUBMIT_PATH}/{upstream_task_id}",
                pin_host=False,
            )
            result_url = resolve_upstream_url(
                base,
                submit.get("result_url"),
                f"{SUBMIT_PATH}/{upstream_task_id}/result",
                pin_host=False,
            )
            if submit.get("backend"):
                known_backend = submit["backend"]
            if isinstance(submit.get("file_names"), list) and submit["file_names"]:
                known_file_names = submit["file_names"]

            if on_update is not None:
                await on_update(
                    upstream_task_id=upstream_task_id,
                    backend=known_backend,
                    file_names=known_file_names,
                )

            # ② 轮询
            status = (submit.get("status") or "").lower()
            poll_step = 0
            transient_errors = 0
            max_interval = float(max(1, instance.poll_interval))

            while status not in DONE_STATUSES:
                if status in FAIL_STATUSES:
                    raise RuntimeError(submit.get("error") or "gateway task failed")

                delay = min(max_interval, 0.5 if poll_step == 0 else (1.0 if poll_step == 1 else max_interval))
                poll_step += 1
                await asyncio.sleep(delay)

                try:
                    st = await client.get(status_url, headers=headers, timeout=poll_timeout())
                except httpx.TransportError as exc:
                    transient_errors += 1
                    if transient_errors > _MAX_POLL_TRANSIENT_ERRORS:
                        raise RuntimeError(f"gateway poll failed: {exc}") from exc
                    continue

                if st.status_code == 404:
                    raise RuntimeError("gateway task not found")
                if st.status_code in TRANSIENT_POLL_STATUS_CODES:
                    transient_errors += 1
                    if transient_errors > _MAX_POLL_TRANSIENT_ERRORS:
                        st.raise_for_status()
                    continue
                if 400 <= st.status_code < 500 and st.status_code not in (408, 429):
                    msg = extract_error_from_bytes(st.content, f"HTTP {st.status_code}")
                    raise RuntimeError(msg)
                st.raise_for_status()

                transient_errors = 0
                body = st.json()
                status = (body.get("status") or "").lower()
                if body.get("backend") and body["backend"] != known_backend:
                    known_backend = body["backend"]
                    if on_update is not None:
                        await on_update(backend=known_backend)

                if status in FAIL_STATUSES:
                    raise RuntimeError(body.get("error") or "gateway task failed")

            # ③ 取结果
            while True:
                async with client.stream(
                    "GET", result_url, headers=headers, timeout=result_timeout(timeout)
                ) as rr:
                    if rr.status_code == 202:
                        await rr.aread()
                        await asyncio.sleep(min(1.0, max_interval))
                        continue
                    if rr.status_code == 409:
                        msg = await read_error_message(rr, "gateway task failed")
                        raise RuntimeError(msg)
                    if 400 <= rr.status_code < 500 and rr.status_code not in (408, 429):
                        msg = await read_error_message(rr, f"HTTP {rr.status_code}")
                        raise RuntimeError(msg)
                    rr.raise_for_status()

                    if task_id is not None:
                        return await save_upstream_response(
                            rr,
                            task_id,
                            response_format_zip=response_format_zip,
                            known_backend=known_backend,
                            known_file_names=known_file_names,
                            upstream_task_id=upstream_task_id,
                        )

                    raw = await rr.aread()
                    result = json.loads(raw.decode("utf-8"))
                    if upstream_task_id and isinstance(result, dict):
                        result.setdefault("task_id", upstream_task_id)
                    return result

    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        return True
