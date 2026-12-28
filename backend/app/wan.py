"""Is this request from the LAN, or did it come in off the internet?

A deployment may be published through a Cloudflare Tunnel, and **WAN traffic
reaches the app on localhost without ever traversing Traefik** - so there is no
proxy in front to gate anything, and any route that is safe only because "it is
LAN-only" has to say so itself.

**The gate reads EVERY address the request carries, and admits only if none is
globally routable.** Not the leftmost `X-Forwarded-For` entry, which is the
right answer for *banning* somebody and the wrong one for *authorising* them:
a caller sends their own `X-Forwarded-For` and **Cloudflare APPENDS to it
rather than replacing it**, so `X-Forwarded-For: 127.0.0.1` from anywhere on
the internet would otherwise open the route. Entries can be added; the real one
the edge appends cannot be removed. (Promoted from hmtrip 1.2.1, hmtrip#42.)

**`is_global`, not `is_private`.** The question is "could this address have
come from the internet", and only `is_global` asks it: `is_private` is about
membership of the private ranges, which is a different set and has moved
between CPython versions (the documentation ranges were added to it in 3.11.4).
A gate should not depend on which interpreter it is running on.

**And `203.0.113.9` is not a test of this.** Measured on this image's Python:
`is_global` is False for it, because the documentation ranges are not globally
routable - so the gate admits it and a test using it to stand in for "the
internet" passes whether the gate works or not. Use a real routable address.
Nothing is lost by admitting one: an attacker cannot have a documentation
address as their real source, since Cloudflare appends the address it saw.

**A request carrying `CF-Connecting-IP` at all is WAN**, whatever the addresses
say: Cloudflare sets that header itself and a client cannot forge it past the
edge.
"""
import ipaddress
from typing import Optional

from fastapi import Request


def is_local(request: Request) -> bool:
    """True only if nothing about this request says it came from the internet."""
    if request.headers.get("cf-connecting-ip"):
        return False

    seen = []
    if request.client:
        seen.append(request.client.host)
    seen += (request.headers.get("x-forwarded-for") or "").split(",")

    for raw in seen:
        try:
            addr = ipaddress.ip_address(raw.strip())
        except ValueError:
            continue          # a header we cannot parse decides nothing
        if addr.is_global:
            return False
    return True


def bearer(request: Request) -> Optional[str]:
    header = request.headers.get("authorization") or ""
    return header[7:] if header.lower().startswith("bearer ") else None
