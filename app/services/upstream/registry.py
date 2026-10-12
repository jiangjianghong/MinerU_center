# app/services/upstream/registry.py
from .base import UpstreamProtocol
from .file_parse import FileParseProtocol
from .async_gateway import AsyncGatewayProtocol

_PROTOCOLS: dict[str, UpstreamProtocol] = {
    "file_parse": FileParseProtocol(),
    "async_gateway": AsyncGatewayProtocol(),
}


def get_protocol(name: str | None) -> UpstreamProtocol:
    return _PROTOCOLS.get(name or "file_parse", _PROTOCOLS["file_parse"])
