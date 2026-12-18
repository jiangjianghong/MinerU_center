"""MinerU 3.x official asynchronous protocol (/tasks -> poll -> /result)."""

import asyncio
from contextlib import ExitStack
import json
from typing import Any, Awaitable, Callable

import httpx

from ...models.instance import MinerUInstance
from .base import UpstreamProtocol
from .common import (
    MINERU_FORM_FIELDS,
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

DONE_STATUSES = frozenset({"completed"})
FAIL_STATUSES = frozenset({"failed"})
_MAX_POLL_TRANSIENT_ERRORS = 3


class MinerUAsyncProtocol(UpstreamProtocol):
    """MinerU 3.x official async API: POST /tasks -> GET /tasks/{id} -> GET /tasks/{id}/result."""

    def __init__(self, transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None):
        self._transport = transport

    def _headers(self, instance: MinerUInstance) -> dict[str, str]:
        if instance.api_key:
            return {"Authorization": f"Bearer {instance.api_key}"}
        return {}

    async def _maybe_notify(
        self,
        on_update: Callable[..., Awaitable[None]] | None,
        *,
        upstream_task_id: str | None = None,
        backend: str | None = None,
        file_names: list[str] | None = None,
    ) -> None:
        if on_update is not None:
            await on_update(
                upstream_task_id=upstream_task_id,
                backend=backend,
                file_names=file_names,
            )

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
            allowed_fields=MINERU_FORM_FIELDS,
            include_model=False,
        )
        response_format_zip = to_bool(payload.get("response_format_zip", False))
        known_backend = resolve_backend(payload, instance)
        known_file_names: list[str] | None = None
        if payload.get("uploads"):
            known_file_names = [item["stem"] for item in payload["uploads"] if item.get("stem")]

        async with borrow_client(self._transport) as client:
            # 1. Submit async task
            with ExitStack() as stack:
                files = open_upload_files(payload, stack)
                resp = await client.post(
                    f"{base}/tasks",
                    files=files,
                    data=data,
                    headers=headers,
                    timeout=submit_timeout(timeout),
                )

            if resp.status_code in (404, 405):
                raise NonRetryableUpstreamError(
                    f"Upstream {base} does not support async /tasks (HTTP {resp.status_code})"
                )
            if 400 <= resp.status_code < 500 and resp.status_code not in (408, 429):
                msg = extract_error_from_bytes(resp.content, f"HTTP {resp.status_code}")
                raise NonRetryableUpstreamError(msg)
            resp.raise_for_status()

            submit = resp.json()
            upstream_task_id = submit.get("task_id")
            if not upstream_task_id:
                raise RuntimeError("Upstream /tasks response missing task_id")

            status_url = resolve_upstream_url(
                base, submit.get("status_url"), f"/tasks/{upstream_task_id}", pin_host=True
            )
            result_url = resolve_upstream_url(
                base, submit.get("result_url"), f"/tasks/{upstream_task_id}/result", pin_host=True
            )
            if submit.get("backend"):
                known_backend = submit["backend"]
            if isinstance(submit.get("file_names"), list) and submit["file_names"]:
                known_file_names = submit["file_names"]

            await self._maybe_notify(
                on_update,
                upstream_task_id=upstream_task_id,
                backend=known_backend,
                file_names=known_file_names,
            )

            # 2. Poll until completed/failed
            status = (submit.get("status") or "").lower()
            poll_step = 0
            transient_errors = 0
            max_interval = float(max(1, instance.poll_interval))

            while status not in DONE_STATUSES:
                if status in FAIL_STATUSES:
                    raise RuntimeError(submit.get("error") or "Upstream task failed")

                delay = min(max_interval, 0.5 if poll_step == 0 else (1.0 if poll_step == 1 else max_interval))
                poll_step += 1
                await asyncio.sleep(delay)

                try:
                    st = await client.get(status_url, headers=headers, timeout=poll_timeout())
                except httpx.TransportError as exc:
                    transient_errors += 1
                    if transient_errors > _MAX_POLL_TRANSIENT_ERRORS:
                        raise RuntimeError(f"Upstream poll failed: {exc}") from exc
                    continue

                if st.status_code == 404:
                    raise RuntimeError("Upstream task not found")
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

                changed = False
                if body.get("backend") and body["backend"] != known_backend:
                    known_backend = body["backend"]
                    changed = True
                if isinstance(body.get("file_names"), list) and body["file_names"] and body["file_names"] != known_file_names:
                    known_file_names = body["file_names"]
                    changed = True
                if changed:
                    await self._maybe_notify(
                        on_update,
                        backend=known_backend,
                        file_names=known_file_names,
                    )

                if status in FAIL_STATUSES:
                    raise RuntimeError(body.get("error") or "Upstream task failed")

            # 3. Fetch result (handle 202 race / 409 failed)
            while True:
                async with client.stream(
                    "GET", result_url, headers=headers, timeout=result_timeout(timeout)
                ) as rr:
                    if rr.status_code == 202:
                        await rr.aread()
                        await asyncio.sleep(min(1.0, max_interval))
                        continue
                    if rr.status_code == 409:
                        msg = await read_error_message(rr, "Upstream task failed")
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
                    ct = (rr.headers.get("content-type") or "").lower()
                    if "zip" in ct or (response_format_zip and "json" not in ct):
                        return {"zip_bytes": raw, "backend": known_backend, "file_names": known_file_names}
                    parsed = json.loads(raw.decode("utf-8"))
                    if isinstance(parsed, dict) and known_backend and not parsed.get("backend"):
                        parsed["backend"] = known_backend
                    return parsed

    async def health_check(self, instance: MinerUInstance, timeout: int) -> bool:
        base = instance.url.rstrip("/")
        headers = self._headers(instance)
        try:
            async with borrow_client(self._transport) as client:
                resp = await client.get(f"{base}/health", headers=headers, timeout=timeout)
                if resp.status_code == 200:
                    return True
                if resp.status_code == 404:
                    fallback = await client.get(
                        f"{base}/openapi.json", headers=headers, timeout=timeout
                    )
                    return fallback.status_code == 200
                return False
        except Exception:
            return False
