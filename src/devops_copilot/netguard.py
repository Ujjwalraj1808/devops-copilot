"""Who is calling, and how much may they send: client address behind a proxy, and a body limit for every request.

Forwarded headers are believed only when the direct peer is a configured proxy (TRUSTED_PROXIES). Anyone can send an
X-Forwarded-For header, so without that check a caller could pick a new rate-limit bucket for every request.
"""

import ipaddress
from collections.abc import Callable, Iterable

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Address = ipaddress.IPv4Address | ipaddress.IPv6Address
BODY_TOO_LARGE = "Request body is too large."


def parse_networks(value: str) -> tuple[Network, ...]:
    """TRUSTED_PROXIES: comma-separated addresses or CIDR ranges."""
    try:
        return tuple(ipaddress.ip_network(part.strip(), strict=False) for part in value.split(",") if part.strip())
    except ValueError as e:
        raise ValueError(f"TRUSTED_PROXIES must list IP addresses or CIDR ranges: {e}") from e


def _address(value: str) -> Address | None:
    try:
        parsed = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    return getattr(parsed, "ipv4_mapped", None) or parsed


def _trusted(address: Address, trusted: Iterable[Network]) -> bool:
    return any(address in network for network in trusted)


def _bucket(address: Address) -> str:
    """One IPv6 customer usually controls a whole /64, so count that as one client."""
    if address.version == 6:
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


def from_trusted_proxy(peer: str | None, trusted: Iterable[Network]) -> bool:
    address = _address(peer or "")
    return address is not None and _trusted(address, trusted)


def client_address(peer: str | None, forwarded_for: list[str], trusted: Iterable[Network]) -> str:
    """The rate-limit key: the peer, or the address a trusted proxy reports for it.

    X-Forwarded-For is read from the right, because each proxy appends the address it saw. The first address that is
    not a trusted proxy is the client; everything further left was supplied by that client and proves nothing.
    """
    address = _address(peer or "")
    if address is None:
        return peer or "unknown"
    if _trusted(address, trusted):
        for part in reversed(",".join(forwarded_for).split(",")):
            hop = _address(part)
            if hop is None:  # missing or malformed: do not guess
                break
            if not _trusted(hop, trusted):
                return _bucket(hop)
    return _bucket(address)


class BodyLimit:
    """ASGI middleware that counts the body bytes as they arrive, so a chunked request without Content-Length cannot
    exceed the limit either. Reading stops at the limit; the rest of the body is never buffered."""

    def __init__(self, app: ASGIApp, limit_for: Callable[[str], int]):
        self.app, self.limit_for = app, limit_for

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit, seen = self.limit_for(scope["path"]), 0

        async def counted() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    raise HTTPException(413, BODY_TOO_LARGE)
            return message

        await self.app(scope, counted, send)
