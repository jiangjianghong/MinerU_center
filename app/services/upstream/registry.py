# app/services/upstream/registry.py
from .base import UpstreamProtocol
from .mineru_async import MinerUAsyncProtocol
from .file_parse import FileParseProtocol
from .async_gateway import AsyncGatewayProtocol

_PROTOCOLS: dict[str, UpstreamProtocol] = {
    "mineru_async": MinerUAsyncProtocol(),
    "file_parse": FileParseProtocol(),
    "async_gateway": AsyncGatewayProtocol(),
}


def get_protocol(name: str | None) -> UpstreamProtocol:
    return _PROTOCOLS.get(name or "mineru_async", _PROTOCOLS["mineru_async"])


def resolve_upstream_protocol_name(instance_protocol: str | None, *, is_async: bool) -> str:
    """Resolve upstream protocol from instance configuration and downstream sync/async mode.

    Only uses sync /file_parse when both downstream is sync AND instance is configured as file_parse.
    """
    proto = instance_protocol or "mineru_async"
    if proto == "async_gateway":
        return "async_gateway"
    if proto == "file_parse":
        return "mineru_async" if is_async else "file_parse"
    return "mineru_async"
