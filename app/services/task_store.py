"""Task disk storage and streaming response helpers."""

import asyncio
import base64
import binascii
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Sequence

from fastapi import HTTPException, UploadFile
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ..config import settings

TASKS_DIR = settings.tasks_dir
CHUNK_SIZE = 1 << 20  # 1 MiB
MAX_TASK_STEM_BYTES = 200


def utf8_byte_length(value: str) -> int:
    return len(value.encode("utf-8"))


def truncate_to_utf8_bytes(value: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    truncated = encoded[:max_bytes]
    while truncated:
        try:
            return truncated.decode("utf-8")
        except UnicodeDecodeError as exc:
            truncated = truncated[:exc.start]
    return ""


def normalize_task_stem(stem: str, max_bytes: int = MAX_TASK_STEM_BYTES) -> str:
    return truncate_to_utf8_bytes(stem, max_bytes)


def normalize_upload_filename(upload_name: str) -> str:
    sanitized_name = (upload_name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if sanitized_name in ("", ".", ".."):
        sanitized_name = f"upload-{uuid.uuid4()}"
    sanitized_path = Path(sanitized_name)
    normalized_stem = normalize_task_stem(sanitized_path.stem) or f"upload-{uuid.uuid4().hex[:8]}"
    return f"{normalized_stem}{sanitized_path.suffix}"


def build_task_stem_candidate(
    stem: str,
    suffix: str = "",
    max_bytes: int = MAX_TASK_STEM_BYTES,
) -> str:
    if utf8_byte_length(f"{stem}{suffix}") <= max_bytes:
        return f"{stem}{suffix}"
    suffix_bytes = utf8_byte_length(suffix)
    if suffix_bytes >= max_bytes:
        return truncate_to_utf8_bytes(suffix, max_bytes)
    return f"{truncate_to_utf8_bytes(stem, max_bytes - suffix_bytes)}{suffix}"


def uniquify_task_stems(stems: Sequence[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """Assign task-local unique stems while preserving input order."""
    normalized_inputs = [normalize_task_stem(stem) for stem in stems]
    raw_keys = {stem.casefold() for stem in normalized_inputs}
    occurrence_counts: dict[str, int] = {}
    assigned_keys: set[str] = set()
    unique_stems: list[str] = []
    renamed: list[tuple[str, str]] = []

    for stem, normalized_stem in zip(stems, normalized_inputs):
        stem_base = normalized_stem or stem
        stem_key = stem_base.casefold()
        seen_count = occurrence_counts.get(stem_key, 0)
        occurrence_counts[stem_key] = seen_count + 1

        if seen_count == 0 and stem_key not in assigned_keys:
            effective_stem = stem_base
        else:
            suffix = seen_count + 1
            while True:
                candidate = build_task_stem_candidate(stem_base, f"_{suffix}")
                candidate_key = candidate.casefold()
                if candidate_key not in raw_keys and candidate_key not in assigned_keys:
                    effective_stem = candidate
                    break
                suffix += 1

        assigned_keys.add(effective_stem.casefold())
        unique_stems.append(effective_stem)
        if effective_stem != stem:
            renamed.append((stem, effective_stem))

    return unique_stems, renamed


def build_upload_destination(upload_dir: Path, filename: str) -> Path:
    destination = upload_dir / filename
    if not destination.exists():
        return destination
    base_name = Path(filename).stem
    suffix = Path(filename).suffix
    index = 2
    while True:
        candidate = upload_dir / f"{base_name}__upload_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _validate_task_id(task_id: str) -> str:
    if not task_id or "/" in task_id or "\\" in task_id or ".." in task_id:
        raise ValueError(f"Invalid task_id: {task_id!r}")
    return task_id


def get_tasks_root() -> Path:
    return Path(TASKS_DIR).resolve()


def get_task_dir(task_id: str) -> Path:
    _validate_task_id(task_id)
    return get_tasks_root() / task_id


def resolve_path(rel_or_abs: str) -> Path:
    root = get_tasks_root()
    raw = Path(rel_or_abs)
    resolved = raw.resolve() if raw.is_absolute() else (root / raw).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Path escapes tasks root: {rel_or_abs!r}") from exc
    return resolved


def cleanup_path(path: str | Path) -> None:
    try:
        p = Path(path)
        if p.is_file() or p.is_symlink():
            p.unlink(missing_ok=True)
        elif p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def cleanup_uploads(task_id: str) -> None:
    try:
        cleanup_path(get_task_dir(task_id) / "uploads")
    except ValueError:
        pass


def cleanup_task_dir(task_id: str) -> None:
    try:
        cleanup_path(get_task_dir(task_id))
    except ValueError:
        pass


def uploads_exist(uploads: Sequence[dict[str, Any]] | None) -> bool:
    if not uploads:
        return False
    for item in uploads:
        rel_path = item.get("path")
        if not rel_path:
            return False
        try:
            if not resolve_path(rel_path).is_file():
                return False
        except ValueError:
            return False
    return True


async def close_upload_files(files: Sequence[UploadFile]) -> None:
    for upload in files:
        try:
            await upload.close()
        except Exception:
            pass


async def save_upload_files(
    task_id: str,
    files: Sequence[UploadFile],
    *,
    max_bytes: int = 0,
) -> list[dict[str, str]]:
    """Stream incoming multipart uploads directly to disk without memory buffering."""
    task_dir = get_task_dir(task_id)
    uploads_dir = task_dir / "uploads"
    await asyncio.to_thread(uploads_dir.mkdir, parents=True, exist_ok=True)

    stored: list[dict[str, str]] = []
    total_bytes = 0
    try:
        for upload in files:
            raw_name = upload.filename or f"upload-{uuid.uuid4()}"
            filename = normalize_upload_filename(raw_name)
            dest = await asyncio.to_thread(build_upload_destination, uploads_dir, filename)
            handle = await asyncio.to_thread(open, dest, "wb")
            try:
                while True:
                    chunk = await upload.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if max_bytes > 0 and total_bytes > max_bytes:
                        raise HTTPException(status_code=413, detail="File too large")
                    await asyncio.to_thread(handle.write, chunk)
            finally:
                await asyncio.to_thread(handle.close)

            stored.append({
                "original_name": filename,
                "stem": Path(filename).stem,
                "path": f"{task_id}/uploads/{dest.name}",
                "content_type": upload.content_type or "application/octet-stream",
            })

        unique_stems, _ = uniquify_task_stems([item["stem"] for item in stored])
        for item, stem in zip(stored, unique_stems):
            item["stem"] = stem
        return stored
    except Exception:
        await asyncio.to_thread(cleanup_path, task_dir)
        raise
    finally:
        await close_upload_files(files)


def _decode_and_write_base64(dest: Path, file_base64: str, max_bytes: int) -> int:
    try:
        data = base64.b64decode(file_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Invalid file_base64") from exc
    if max_bytes > 0 and len(data) > max_bytes:
        raise HTTPException(status_code=413, detail="File too large")
    with open(dest, "wb") as handle:
        handle.write(data)
    return len(data)


async def save_base64_upload(
    task_id: str,
    file_name: str,
    file_base64: str,
    *,
    max_bytes: int = 0,
) -> dict[str, str]:
    """Decode base64 payload to disk so queued tasks don't retain large buffers."""
    task_dir = get_task_dir(task_id)
    uploads_dir = task_dir / "uploads"
    await asyncio.to_thread(uploads_dir.mkdir, parents=True, exist_ok=True)
    filename = normalize_upload_filename(file_name or "document.pdf")
    dest = await asyncio.to_thread(build_upload_destination, uploads_dir, filename)
    try:
        await asyncio.to_thread(_decode_and_write_base64, dest, file_base64, max_bytes)
    except Exception:
        await asyncio.to_thread(cleanup_path, task_dir)
        raise
    return {
        "original_name": filename,
        "stem": Path(filename).stem,
        "path": f"{task_id}/uploads/{dest.name}",
        "content_type": "application/octet-stream",
    }


def _inspect_json_header(abs_path: Path) -> tuple[int, int, bool]:
    """Return (total_size, open_brace_offset, is_empty_object)."""
    total_size = abs_path.stat().st_size
    with open(abs_path, "rb") as fh:
        head = fh.read(64)
        brace_idx = head.find(b"{")
        if brace_idx == -1:
            raise ValueError(f"Result file is not a JSON object: {abs_path}")
        if total_size - brace_idx <= 64:
            fh.seek(brace_idx)
            tail = fh.read().strip()
            if tail == b"{}":
                return total_size, brace_idx, True
        return total_size, brace_idx, False


async def _iter_file_slice(abs_path: Path, start_offset: int, prefix: bytes, suffix: bytes):
    if prefix:
        yield prefix
    fh = await asyncio.to_thread(open, abs_path, "rb")
    try:
        if start_offset > 0:
            await asyncio.to_thread(fh.seek, start_offset)
        while True:
            chunk = await asyncio.to_thread(fh.read, CHUNK_SIZE)
            if not chunk:
                break
            yield chunk
    finally:
        await asyncio.to_thread(fh.close)
    if suffix:
        yield suffix


async def stream_merged_json_result(
    task_payload: dict[str, Any],
    abs_path: Path,
    *,
    has_backend: bool = True,
) -> Response:
    """Merge status metadata with an on-disk JSON result file in O(1) memory."""
    total_size, brace_idx, is_empty = await asyncio.to_thread(_inspect_json_header, abs_path)
    if is_empty:
        return JSONResponse(
            status_code=200,
            content={**task_payload, "version": None, "results": {}},
        )

    prefix_dict = {
        k: v for k, v in task_payload.items()
        if not (has_backend and k == "backend")
    }
    prefix_json = json.dumps(prefix_dict, ensure_ascii=False)
    prefix_bytes = (prefix_json[:-1] + ",").encode("utf-8") if prefix_dict else b"{"
    start_offset = brace_idx + 1
    content_length = len(prefix_bytes) + (total_size - start_offset)
    return StreamingResponse(
        _iter_file_slice(abs_path, start_offset, prefix_bytes, b""),
        status_code=200,
        media_type="application/json",
        headers={"Content-Length": str(content_length)},
    )


async def stream_wrapped_json_result(
    envelope_without_result: dict[str, Any],
    result_key: str,
    abs_path: Path,
) -> StreamingResponse:
    """Embed an on-disk JSON result file under envelope[result_key] in O(1) memory."""
    file_size = await asyncio.to_thread(lambda: abs_path.stat().st_size)
    key_json = json.dumps(result_key, ensure_ascii=False)
    if envelope_without_result:
        base_json = json.dumps(envelope_without_result, ensure_ascii=False)
        prefix_bytes = (base_json[:-1] + f",{key_json}:").encode("utf-8")
    else:
        prefix_bytes = f"{{{key_json}:".encode("utf-8")
    suffix_bytes = b"}"
    content_length = len(prefix_bytes) + file_size + len(suffix_bytes)
    return StreamingResponse(
        _iter_file_slice(abs_path, 0, prefix_bytes, suffix_bytes),
        status_code=200,
        media_type="application/json",
        headers={"Content-Length": str(content_length)},
    )
