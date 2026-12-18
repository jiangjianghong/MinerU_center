# tests/test_upstream_file_parse.py
import base64
import httpx
import pytest
from app.models.instance import MinerUInstance
from app.services.upstream.file_parse import FileParseProtocol
from app.services.upstream.mineru_async import MinerUAsyncProtocol
from app.services.upstream.registry import get_protocol


def _instance(**kw):
    return MinerUInstance(name="n", url="http://up", backend="pipeline", **kw)


def _payload():
    return {"file_name": "a.pdf",
            "file_base64": base64.b64encode(b"PDFDATA").decode(),
            "backend": "auto"}


async def test_file_parse_posts_to_file_parse_and_returns_json():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = request.content
        return httpx.Response(200, json={"backend": "pipeline", "version": "2",
                                         "results": {"a": {"md_content": "# hi"}}})

    proto = FileParseProtocol(transport=httpx.MockTransport(handler))
    result = await proto.execute(_instance(), _payload(), timeout=30)
    assert captured["url"].endswith("/file_parse")
    assert result["results"]["a"]["md_content"] == "# hi"
    assert b"pipeline" in captured["body"]


def test_registry_returns_mineru_async_by_default():
    assert isinstance(get_protocol("file_parse"), FileParseProtocol)
    assert isinstance(get_protocol("mineru_async"), MinerUAsyncProtocol)
    assert isinstance(get_protocol("unknown-x"), MinerUAsyncProtocol)
