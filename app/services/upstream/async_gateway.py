# app/services/upstream/async_gateway.py
import asyncio
import base64
from typing import Any

import httpx

from ...models.instance import MinerUInstance
from .base import UpstreamProtocol

SUBMIT_PATH = "/v1/doc/tasks"
DONE_STATUSES = {"completed"}
FAIL_STATUSES = {"failed"}

# 透传给网关的表单字段；bool 字段会做 "true"/"false" -> bool 转换
_BOOL_FIELDS = {"return_md", "return_middle_json", "return_model_output",
                "return_images", "return_content_list", "formula_enable",
                "table_enable", "image_analysis", "response_format_zip"}
_PASS_FIELDS = {"lang_list", "parse_method", "effort", "start_page_id",
                "end_page_id", "server_url"} | _BOOL_FIELDS


def _to_bool(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() == "true"


def build_gateway_form(payload: dict[str, Any], instance: MinerUInstance):
    """中心 payload -> (files, data)。"""
    file_name = payload.get("file_name", "document.pdf")
    file_bytes = base64.b64decode(payload.get("file_base64", ""))
    files = [("files", (file_name, file_bytes, "application/octet-stream"))]

    backend = payload.get("backend")
    if backend in (None, "", "auto"):
        backend = instance.backend

    data: dict[str, Any] = {"model": instance.model, "backend": backend}
    for key in _PASS_FIELDS:
        if key in payload and payload[key] is not None:
            data[key] = _to_bool(payload[key]) if key in _BOOL_FIELDS else payload[key]
    return files, data


class AsyncGatewayProtocol(UpstreamProtocol):
    """异步网关协议：提交 -> 轮询 -> 取结果。"""

    def __init__(self, transport: httpx.BaseTransport | None = None):
        self._transport = transport

    def _headers(self, instance: MinerUInstance) -> dict[str, str]:
        return {"Authorization": f"Bearer {instance.api_key}"}

    async def execute(self, instance: MinerUInstance, payload: dict[str, Any],
                      *, timeout: int) -> dict[str, Any]:
        base = instance.url.rstrip("/")
        files, data = build_gateway_form(payload, instance)
        async with httpx.AsyncClient(timeout=timeout + 10, transport=self._transport) as client:
            # ① 提交
            resp = await client.post(f"{base}{SUBMIT_PATH}", files=files, data=data,
                                     headers=self._headers(instance))
            resp.raise_for_status()
            submit = resp.json()
            task_id = submit.get("task_id")
            status_url = submit.get("status_url") or f"{base}{SUBMIT_PATH}/{task_id}"
            result_url = submit.get("result_url") or f"{base}{SUBMIT_PATH}/{task_id}/result"

            # ② 轮询
            while True:
                st = await client.get(status_url, headers=self._headers(instance))
                st.raise_for_status()
                body = st.json()
                status = (body.get("status") or "").lower()
                if status in FAIL_STATUSES:
                    raise RuntimeError(body.get("error") or "gateway task failed")
                if status in DONE_STATUSES:
                    break
                await asyncio.sleep(instance.poll_interval)

            # ③ 取结果
            rr = await client.get(result_url, headers=self._headers(instance))
            rr.raise_for_status()
            result = rr.json()
            if task_id:
                result.setdefault("task_id", task_id)
            return result

    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        # 无健康端点：由 instance_pool 对 async_gateway 跳过探测，这里恒 True
        return True
