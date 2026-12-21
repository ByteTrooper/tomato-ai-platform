"""One HTTP client for the whole process.

Every completion makes at least two outbound calls: the cache embedding first, then
the provider. Building a fresh httpx.AsyncClient per call meant a fresh TLS
handshake per call, which showed up as seconds of gateway overhead once 50 requests
arrived at the same time on the free instance.

`async with borrowed() as client:` keeps the call sites reading the same way while
handing out the shared client and leaving it open afterwards, so a stream that is
still being consumed is never cut off by a context manager exit.
"""
import httpx

from ..config import settings

_client = None


def client():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.upstream_timeout_s, connect=10.0),
            limits=httpx.Limits(max_connections=100, max_keepalive_connections=50,
                                keepalive_expiry=30.0),
        )
    return _client


class borrowed:
    """Hands out the shared client without closing it."""

    async def __aenter__(self):
        return client()

    async def __aexit__(self, *exc):
        return False


async def close():
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
