"""Shared per-event-loop httpx AsyncClient pool for upstream requests."""

import asyncio
from contextlib import asynccontextmanager
from typing import AsyncIterator

import httpx

_CLIENTS: dict[int, tuple[asyncio.AbstractEventLoop, httpx.AsyncClient]] = {}

_DEFAULT_LIMITS = httpx.Limits(
    max_connections=200,
    max_keepalive_connections=50,
    keepalive_expiry=60.0,
)


def get_shared_client() -> httpx.AsyncClient:
    """Return a pooled AsyncClient bound to the current running event loop."""
    loop = asyncio.get_running_loop()
    loop_id = id(loop)
    entry = _CLIENTS.get(loop_id)
    if entry is not None:
        cached_loop, client = entry
        if cached_loop is loop and not cached_loop.is_closed() and not client.is_closed:
            return client
        _CLIENTS.pop(loop_id, None)

    client = httpx.AsyncClient(limits=_DEFAULT_LIMITS)
    _CLIENTS[loop_id] = (loop, client)
    return client


@asynccontextmanager
async def borrow_client(
    transport: httpx.BaseTransport | httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    """Yield a shared pooled client in production or an isolated one for injected transport."""
    if transport is not None:
        async with httpx.AsyncClient(transport=transport, limits=_DEFAULT_LIMITS) as client:
            yield client
        return
    yield get_shared_client()


async def close_shared_client() -> None:
    """Close all cached httpx clients on shutdown."""
    entries = list(_CLIENTS.values())
    _CLIENTS.clear()
    for loop, client in entries:
        if not client.is_closed and not loop.is_closed():
            try:
                await client.aclose()
            except Exception:
                pass
