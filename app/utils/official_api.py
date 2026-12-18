"""Helpers matching MinerU 3.4.5 official FastAPI contract and smart GZip middleware."""

from dataclasses import dataclass
from typing import Annotated, Any, Optional

from fastapi import File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware, GZipResponder, IdentityResponder
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..services import task_store
from .envelope import envelope_status
from .time import to_official_iso

API_PROTOCOL_VERSION = 2
DEFAULT_PROCESSING_WINDOW_SIZE = 64

FILE_PARSE_TASK_ID_HEADER = "X-MinerU-Task-Id"
FILE_PARSE_TASK_STATUS_HEADER = "X-MinerU-Task-Status"
FILE_PARSE_TASK_STATUS_URL_HEADER = "X-MinerU-Task-Status-Url"
FILE_PARSE_TASK_RESULT_URL_HEADER = "X-MinerU-Task-Result-Url"

ALLOWED_PARSE_METHODS = frozenset({"auto", "txt", "ocr"})
_EXCLUDED_GZIP_CONTENT_TYPES = frozenset({
    "application/zip",
    "application/x-zip-compressed",
    "application/gzip",
    "application/x-gzip",
    "application/octet-stream",
})


class _SmartGZipResponder(GZipResponder):
    async def send_with_compression(self, message: Message) -> None:
        await super().send_with_compression(message)
        if message["type"] == "http.response.start":
            headers = Headers(raw=self.initial_message["headers"])
            content_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type in _EXCLUDED_GZIP_CONTENT_TYPES:
                self.content_type_is_excluded = True


class SmartGZipMiddleware(GZipMiddleware):
    """Compress large JSON responses while bypassing already-compressed ZIP streams."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        responder: ASGIApp
        if "gzip" in headers.get("Accept-Encoding", ""):
            responder = _SmartGZipResponder(
                self.app, self.minimum_size, compresslevel=self.compresslevel
            )
        else:
            responder = IdentityResponder(self.app, self.minimum_size)
        await responder(scope, receive, send)


@dataclass
class ParseRequestOptions:
    files: list[UploadFile]
    lang_list: list[str]
    backend: str
    effort: str
    parse_method: str
    formula_enable: bool
    table_enable: bool
    image_analysis: bool
    server_url: Optional[str]
    return_md: bool
    return_middle_json: bool
    return_model_output: bool
    return_content_list: bool
    return_images: bool
    response_format_zip: bool
    return_original_file: bool
    client_side_output_generation: bool
    start_page_id: int
    end_page_id: int

    def to_payload(self, uploads: list[dict[str, str]]) -> dict[str, Any]:
        return {
            "uploads": uploads,
            "file_name": ", ".join(item["original_name"] for item in uploads),
            "lang_list": list(self.lang_list),
            "backend": self.backend,
            "effort": self.effort,
            "parse_method": self.parse_method,
            "formula_enable": self.formula_enable,
            "table_enable": self.table_enable,
            "image_analysis": self.image_analysis,
            "server_url": self.server_url,
            "return_md": self.return_md,
            "return_middle_json": self.return_middle_json,
            "return_model_output": self.return_model_output,
            "return_content_list": self.return_content_list,
            "return_images": self.return_images,
            "response_format_zip": self.response_format_zip,
            "return_original_file": self.return_original_file,
            "client_side_output_generation": self.client_side_output_generation,
            "start_page_id": self.start_page_id,
            "end_page_id": self.end_page_id,
        }


async def parse_request_form(
    files: Annotated[list[UploadFile], File(...)],
    lang_list: Annotated[list[str], Form()] = ["ch"],
    backend: Annotated[str, Form()] = "auto",
    effort: Annotated[str, Form()] = "medium",
    parse_method: Annotated[str, Form()] = "auto",
    formula_enable: Annotated[bool, Form()] = True,
    table_enable: Annotated[bool, Form()] = True,
    image_analysis: Annotated[bool, Form()] = True,
    server_url: Annotated[Optional[str], Form()] = None,
    return_md: Annotated[bool, Form()] = True,
    return_middle_json: Annotated[bool, Form()] = False,
    return_model_output: Annotated[bool, Form()] = False,
    return_content_list: Annotated[bool, Form()] = False,
    return_images: Annotated[bool, Form()] = False,
    response_format_zip: Annotated[bool, Form()] = False,
    return_original_file: Annotated[bool, Form()] = False,
    client_side_output_generation: Annotated[bool, Form()] = False,
    start_page_id: Annotated[int, Form()] = 0,
    end_page_id: Annotated[int, Form()] = 99999,
) -> ParseRequestOptions:
    if not files:
        raise HTTPException(status_code=400, detail="No files uploaded")

    if parse_method not in ALLOWED_PARSE_METHODS:
        await task_store.close_upload_files(files)
        raise HTTPException(
            status_code=400,
            detail="Invalid parse_method. Allowed values: " + ", ".join(sorted(ALLOWED_PARSE_METHODS)),
        )

    normalized_backend = (backend or "").strip() or "auto"
    normalized_langs = [
        lang.strip() for lang in (lang_list or []) if isinstance(lang, str) and lang.strip()
    ] or ["ch"]
    normalized_server_url = None if server_url == "" else server_url

    if client_side_output_generation:
        return_md = False
        return_middle_json = True
        return_model_output = True
        return_content_list = False
        return_images = True

    effective_return_original_file = bool(return_original_file and response_format_zip)
    return ParseRequestOptions(
        files=list(files),
        lang_list=normalized_langs,
        backend=normalized_backend,
        effort=effort,
        parse_method=parse_method,
        formula_enable=formula_enable,
        table_enable=table_enable,
        image_analysis=image_analysis,
        server_url=normalized_server_url,
        return_md=return_md,
        return_middle_json=return_middle_json,
        return_model_output=return_model_output,
        return_content_list=return_content_list,
        return_images=return_images,
        response_format_zip=response_format_zip,
        return_original_file=effective_return_original_file,
        client_side_output_generation=client_side_output_generation,
        start_page_id=start_page_id,
        end_page_id=end_page_id,
    )


def map_wire_status(raw_status: Any) -> str:
    try:
        return envelope_status(raw_status)
    except ValueError:
        s = str(raw_status or "").lower()
        if s in ("pending", "processing", "completed", "failed"):
            return s
        if s == "running":
            return "processing"
        if s in ("timeout", "cancelled"):
            return "failed"
        return "pending"


def to_official_status_payload(
    record: dict[str, Any],
    request: Request,
    *,
    queued_ahead: int | None = None,
) -> dict[str, Any]:
    task_id = record["task_id"]
    payload: dict[str, Any] = {
        "task_id": task_id,
        "status": record["status"],
        "backend": record.get("backend"),
        "file_names": record.get("file_names") or [],
        "created_at": to_official_iso(record.get("created_at")),
        "started_at": to_official_iso(record.get("started_at")),
        "completed_at": to_official_iso(record.get("completed_at")),
        "error": record.get("error"),
        "status_url": str(request.url_for("get_async_task_status", task_id=task_id)),
        "result_url": str(request.url_for("get_async_task_result", task_id=task_id)),
    }
    if queued_ahead is not None:
        payload["queued_ahead"] = queued_ahead
    return payload


def _attach_file_parse_headers(response: Response, payload: dict[str, Any]) -> None:
    response.headers[FILE_PARSE_TASK_ID_HEADER] = str(payload["task_id"])
    response.headers[FILE_PARSE_TASK_STATUS_HEADER] = str(payload["status"])
    response.headers[FILE_PARSE_TASK_STATUS_URL_HEADER] = str(payload["status_url"])
    response.headers[FILE_PARSE_TASK_RESULT_URL_HEADER] = str(payload["result_url"])


async def build_completed_result_response(
    record: dict[str, Any],
    request: Request,
    *,
    sync_file_parse: bool,
) -> Response:
    task_id = record["task_id"]
    result_path = record.get("result_path")
    result_ct = (record.get("result_content_type") or "").lower()
    is_zip = bool(record.get("response_format_zip")) or ("zip" in result_ct)

    if result_path:
        try:
            abs_path = task_store.resolve_path(result_path)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="Task not found") from exc
        if not abs_path.is_file():
            raise HTTPException(status_code=404, detail="Task result file not found")

        if is_zip:
            resp = FileResponse(
                path=str(abs_path),
                media_type="application/zip",
                filename=f"{task_id}.zip",
                status_code=200,
            )
            if sync_file_parse:
                _attach_file_parse_headers(resp, to_official_status_payload(record, request))
            return resp

        if sync_file_parse:
            task_payload = to_official_status_payload(record, request)
            return await task_store.stream_merged_json_result(
                task_payload,
                abs_path,
                has_backend=bool(record.get("result_has_backend", True)),
            )

        return FileResponse(
            path=str(abs_path),
            media_type="application/json",
            status_code=200,
        )

    # Legacy inline DB / memory dict fallback
    raw = record.get("result") or {}
    backend = raw.get("backend") or record.get("backend")
    version = raw.get("version") or record.get("version")
    results = raw.get("results", {})
    if sync_file_parse:
        task_payload = to_official_status_payload(record, request)
        return JSONResponse(
            status_code=200,
            content={
                **task_payload,
                "backend": backend,
                "version": version,
                "results": results,
            },
        )
    return JSONResponse(
        status_code=200,
        content={
            "backend": backend,
            "version": version,
            "results": results,
        },
    )


def build_non_completed_result_response(
    record: dict[str, Any],
    request: Request,
) -> JSONResponse:
    payload = to_official_status_payload(record, request)
    if record["status"] in ("pending", "processing"):
        return JSONResponse(
            status_code=202,
            content={**payload, "message": "Task result is not ready yet"},
        )
    return JSONResponse(
        status_code=409,
        content={**payload, "message": "Task execution failed"},
    )
