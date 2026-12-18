"""Shared helpers for upstream protocol adapters."""

import asyncio
import base64
from contextlib import ExitStack
from dataclasses import dataclass
import io
import json
import os
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import httpx

from ...models.instance import MinerUInstance
from .. import task_store

UPSTREAM_ENVELOPE_KEYS = frozenset({
    "task_id", "status", "file_names", "created_at", "started_at",
    "completed_at", "error", "status_url", "result_url", "queued_ahead",
    "message",
})

MINERU_FORM_FIELDS = frozenset({
    "lang_list", "effort", "parse_method", "formula_enable", "table_enable",
    "image_analysis", "server_url", "return_md", "return_middle_json",
    "return_model_output", "return_content_list", "return_images",
    "response_format_zip", "return_original_file",
    "client_side_output_generation", "start_page_id", "end_page_id",
})

_INTERNAL_KEYS = frozenset({"uploads", "file_base64", "file_name", "backend", "target_instance_id"})
_BOOL_FIELDS = frozenset({
    "formula_enable", "table_enable", "image_analysis",
    "return_md", "return_middle_json", "return_model_output",
    "return_content_list", "return_images", "response_format_zip",
    "return_original_file", "client_side_output_generation",
})
TRANSIENT_POLL_STATUS_CODES = frozenset({502, 503, 504})


class NonRetryableUpstreamError(RuntimeError):
    """Error raised when retrying on another attempt/node should be skipped."""


@dataclass
class UpstreamResult:
    result_path: str
    content_type: str
    size: int
    backend: str | None = None
    version: str | None = None
    file_names: list[str] | None = None
    upstream_task_id: str | None = None
    has_backend: bool = True


def to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def resolve_backend(payload: dict[str, Any], instance: MinerUInstance) -> str | None:
    """Resolve effective upstream backend without mutating payload.

    Returns None when both task and instance specify auto/empty so the field is
    omitted from the upstream multipart request (MinerU 3.4.5 rejects 'auto').
    """
    req_backend = (payload.get("backend") or "").strip() if isinstance(payload.get("backend"), str) else ""
    if req_backend and req_backend != "auto":
        return req_backend

    inst_backend = str(instance.backend or "").strip()
    if inst_backend and inst_backend != "auto":
        return inst_backend

    return None


def open_upload_files(
    payload: dict[str, Any],
    stack: ExitStack,
) -> list[tuple[str, tuple[str, Any, str]]]:
    """Open on-disk upload files (or fallback base64 buffer) for streaming upload."""
    uploads = payload.get("uploads") or []
    if uploads:
        files: list[tuple[str, tuple[str, Any, str]]] = []
        for item in uploads:
            abs_path = task_store.resolve_path(item["path"])
            fh = stack.enter_context(open(abs_path, "rb"))
            original_name = item.get("original_name") or abs_path.name
            content_type = item.get("content_type") or "application/octet-stream"
            files.append(("files", (original_name, fh, content_type)))
        return files

    file_name = payload.get("file_name") or "document.pdf"
    file_bytes = base64.b64decode(payload.get("file_base64", "") or "")
    buf = io.BytesIO(file_bytes)
    stack.enter_context(buf)
    return [("files", (file_name, buf, "application/pdf"))]


def build_form_dict(
    payload: dict[str, Any],
    instance: MinerUInstance,
    *,
    allowed_fields: frozenset[str] | None = None,
    include_model: bool = False,
    coerce_bool_fields: bool = False,
) -> dict[str, Any]:
    """Build multipart form dictionary compatible with httpx AsyncClient."""
    data: dict[str, Any] = {}
    if include_model and instance.model is not None:
        data["model"] = instance.model

    effective_backend = resolve_backend(payload, instance)
    if effective_backend is not None:
        data["backend"] = effective_backend

    for key, value in payload.items():
        if key in _INTERNAL_KEYS or value is None:
            continue
        if allowed_fields is not None and key not in allowed_fields:
            continue
        if coerce_bool_fields and key in _BOOL_FIELDS:
            data[key] = to_bool(value)
        else:
            data[key] = value
    return data


def submit_timeout(total_timeout: int) -> httpx.Timeout:
    write_t = max(60.0, float(total_timeout))
    read_t = min(max(30.0, float(total_timeout)), 120.0)
    return httpx.Timeout(connect=15.0, write=write_t, read=read_t, pool=30.0)


def poll_timeout() -> httpx.Timeout:
    return httpx.Timeout(connect=15.0, write=15.0, read=30.0, pool=30.0)


def result_timeout(total_timeout: int) -> httpx.Timeout:
    read_t = max(120.0, float(total_timeout))
    return httpx.Timeout(connect=15.0, write=15.0, read=read_t, pool=30.0)


def sync_timeout(total_timeout: int) -> httpx.Timeout:
    t = float(total_timeout) + 10.0
    return httpx.Timeout(connect=15.0, write=t, read=t, pool=30.0)


def extract_error_from_bytes(raw: bytes, default: str) -> str:
    if not raw:
        return default
    text = raw.decode("utf-8", errors="replace").strip()
    if not text:
        return default
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            for key in ("error", "detail", "message"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    return val.strip()
                if val is not None and key == "detail":
                    return str(val)
    except json.JSONDecodeError:
        pass
    return text[:500]


async def read_error_message(resp: httpx.Response, default: str) -> str:
    try:
        raw = await resp.aread()
    except Exception:
        return default
    return extract_error_from_bytes(raw, default)


def resolve_upstream_url(
    base: str,
    raw_url: str | None,
    fallback_path: str,
    *,
    pin_host: bool = True,
) -> str:
    base_norm = base.rstrip("/") + "/"
    fallback = urljoin(base_norm, fallback_path.lstrip("/"))
    if not raw_url:
        return fallback
    joined = urljoin(base_norm, raw_url)
    if pin_host:
        base_parsed = urlparse(base_norm)
        target_parsed = urlparse(joined)
        if target_parsed.netloc and target_parsed.netloc != base_parsed.netloc:
            joined = urlunparse((
                base_parsed.scheme,
                base_parsed.netloc,
                target_parsed.path,
                target_parsed.params,
                target_parsed.query,
                target_parsed.fragment,
            ))
    return joined


def _tail_contains_envelope_key(tail_bytes: bytes) -> bool:
    if not tail_bytes:
        return False
    tail_text = tail_bytes.decode("utf-8", errors="ignore")
    for key in UPSTREAM_ENVELOPE_KEYS:
        if f'"{key}"' in tail_text:
            return True
    return False


def _inspect_json_fast(
    head_bytes: bytes,
    tail_bytes: bytes,
    known_backend: str | None,
) -> tuple[bool, str | None, str | None, bool]:
    """Inspect JSON prefix/suffix without full json.load on multi-100MB outputs.

    Returns (fast_ok, backend, version, has_backend).
    """
    if _tail_contains_envelope_key(tail_bytes):
        return False, known_backend, None, False

    text = head_bytes.decode("utf-8", errors="ignore")
    idx = text.find("{")
    if idx == -1:
        return False, known_backend, None, False
    pos = idx + 1
    n = len(text)
    decoder = json.JSONDecoder()

    def skip_ws(p: int) -> int:
        while p < n and text[p] in " \t\r\n":
            p += 1
        return p

    pos = skip_ws(pos)
    if pos < n and text[pos] == "}":
        return True, known_backend, None, False

    found_backend: str | None = None
    has_backend = False
    found_version: str | None = None

    while pos < n:
        pos = skip_ws(pos)
        if pos >= n or text[pos] != '"':
            return False, known_backend, None, False
        try:
            key, next_pos = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            return False, known_backend, None, False
        if not isinstance(key, str) or key in UPSTREAM_ENVELOPE_KEYS:
            return False, known_backend, None, False

        pos = skip_ws(next_pos)
        if pos >= n or text[pos] != ":":
            return False, known_backend, None, False
        pos = skip_ws(pos + 1)

        if key == "results":
            if pos >= n or text[pos] != "{":
                return False, known_backend, None, False
            if found_backend is None and known_backend is not None:
                return False, known_backend, None, False
            return True, found_backend or known_backend, found_version, has_backend

        if key in ("backend", "version"):
            try:
                val, after_val = decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                return False, known_backend, None, False
            if key == "backend":
                if val is not None and not isinstance(val, str):
                    return False, known_backend, None, False
                found_backend = val
                has_backend = True
            else:
                if val is not None and not isinstance(val, str):
                    return False, known_backend, None, False
                found_version = val
            pos = skip_ws(after_val)
            if pos < n and text[pos] == ",":
                pos += 1
                continue
            return False, known_backend, None, False

        return False, known_backend, None, False

    return False, known_backend, None, False


def _normalize_json_file(
    final_path: Path,
    known_backend: str | None,
    known_file_names: list[str] | None,
) -> tuple[int, str | None, str | None, list[str] | None, bool]:
    """Strip upstream envelope keys and ensure clean {backend, version, results} JSON."""
    with open(final_path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)

    if not isinstance(raw, dict):
        raise ValueError("Upstream JSON result is not an object")

    backend = raw.get("backend") or known_backend
    version = raw.get("version")
    results = raw.get("results")
    file_names = list(results.keys()) if isinstance(results, dict) and results else known_file_names

    if isinstance(results, dict):
        clean: dict[str, Any] = {
            "backend": backend,
            "version": version,
            "results": results,
        }
        has_backend = True
    else:
        clean = {k: v for k, v in raw.items() if k not in UPSTREAM_ENVELOPE_KEYS}
        if backend is not None and "backend" not in clean:
            clean["backend"] = backend
        has_backend = "backend" in clean

    tmp_path = final_path.with_name(f".{final_path.name}.norm.{uuid.uuid4().hex[:8]}")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(clean, fh, ensure_ascii=False)
        os.replace(tmp_path, final_path)
    except Exception:
        task_store.cleanup_path(tmp_path)
        raise

    return final_path.stat().st_size, backend, version, file_names, has_backend


async def save_upstream_response(
    resp: httpx.Response,
    task_id: str,
    *,
    response_format_zip: bool,
    known_backend: str | None,
    known_file_names: list[str] | None,
    upstream_task_id: str | None = None,
) -> UpstreamResult:
    """Stream an upstream HTTP result response to disk without full memory buffering."""
    content_type = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    is_zip = ("zip" in content_type) or (response_format_zip and "json" not in content_type)

    task_dir = task_store.get_task_dir(task_id)
    await asyncio.to_thread(task_dir.mkdir, parents=True, exist_ok=True)
    rel_name = "result.zip" if is_zip else "result.json"
    final_path = task_dir / rel_name
    tmp_path = task_dir / f".{rel_name}.tmp.{uuid.uuid4().hex[:8]}"

    head_buf = bytearray()
    tail_buf = bytearray()
    total_size = 0

    handle = await asyncio.to_thread(open, tmp_path, "wb")
    try:
        async for chunk in resp.aiter_bytes(chunk_size=task_store.CHUNK_SIZE):
            if not chunk:
                continue
            total_size += len(chunk)
            await asyncio.to_thread(handle.write, chunk)
            if not is_zip:
                if len(head_buf) < 16384:
                    need = 16384 - len(head_buf)
                    head_buf.extend(chunk[:need])
                if len(chunk) >= 8192:
                    tail_buf = bytearray(chunk[-8192:])
                else:
                    tail_buf.extend(chunk)
                    if len(tail_buf) > 8192:
                        del tail_buf[:len(tail_buf) - 8192]
    except Exception:
        await asyncio.to_thread(handle.close)
        await asyncio.to_thread(task_store.cleanup_path, tmp_path)
        raise

    await asyncio.to_thread(handle.close)
    await asyncio.to_thread(os.replace, tmp_path, final_path)

    if is_zip:
        return UpstreamResult(
            result_path=f"{task_id}/{rel_name}",
            content_type="application/zip",
            size=total_size,
            backend=known_backend,
            version=None,
            file_names=known_file_names,
            upstream_task_id=upstream_task_id,
            has_backend=False,
        )

    fast_ok, backend, version, has_backend = _inspect_json_fast(
        bytes(head_buf), bytes(tail_buf), known_backend
    )
    if fast_ok:
        return UpstreamResult(
            result_path=f"{task_id}/{rel_name}",
            content_type="application/json",
            size=total_size,
            backend=backend,
            version=version,
            file_names=known_file_names,
            upstream_task_id=upstream_task_id,
            has_backend=has_backend,
        )

    norm_size, backend, version, file_names, has_backend = await asyncio.to_thread(
        _normalize_json_file, final_path, known_backend, known_file_names
    )
    return UpstreamResult(
        result_path=f"{task_id}/{rel_name}",
        content_type="application/json",
        size=norm_size,
        backend=backend,
        version=version,
        file_names=file_names,
        upstream_task_id=upstream_task_id,
        has_backend=has_backend,
    )
