"""
Limits that keep one visitor, or a burst of them, from overloading the search server.

    client_ip(...)   who is asking, in a form a visitor cannot simply fake
    RateLimiter      token bucket per visitor, with a fixed cap on memory

Why not X-Forwarded-For: a visitor can send that header themselves and Render passes it on.
On Render every public request comes through Cloudflare, which sets CF-Connecting-IP and
answers 403 to anyone who supplies their own copy (render.com/articles/host-pocketbase-on-render).
So that header is read only on Render (Render sets RENDER=true) or when CLIENT_IP_HEADER names a
header; everywhere else the address is the socket's own.

Stdlib only.
"""
import ipaddress
import math
import os
import threading
import time
from collections import OrderedDict

TRUSTED_HEADER = os.environ.get("CLIENT_IP_HEADER") or ("CF-Connecting-IP" if os.environ.get("RENDER") == "true" else "")


def client_ip(headers, peer, trusted=TRUSTED_HEADER):
    """The visitor's address as a bucket key. IPv6 visitors own a whole /64, so that is the key."""
    values = (headers.get_all(trusted) or []) if trusted else []
    # A missing, repeated or malformed header falls back to the proxy's address: a shared
    # bucket, so a strange request can be slowed down but never gets out of the limit.
    raw = values[0].strip() if len(values) == 1 else peer
    for candidate in (raw, peer):
        try:
            ip = ipaddress.ip_address(candidate.split("%")[0])
        except ValueError:
            continue
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return str(ip) if ip.version == 4 else str(ipaddress.ip_network(f"{ip}/64", strict=False).network_address) + "/64"
    return "unknown"


class RateLimiter:
    """`burst` requests at once, then one more every `every` seconds, per key."""

    def __init__(self, burst, every, max_keys=10000, clock=time.monotonic):
        self.burst, self.every, self.max_keys, self.clock = burst, every, max_keys, clock
        self._b = OrderedDict()   # key -> (tokens, time), least recently used first
        self._lock = threading.Lock()

    def take(self, key):
        """0 when allowed, else the whole seconds to wait."""
        now = self.clock()
        with self._lock:
            tokens, at = self._b.pop(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - at) / self.every)
            ok = tokens >= 1
            self._b[key] = (tokens - 1 if ok else tokens, now)
            while len(self._b) > self.max_keys:
                self._b.popitem(last=False)
        return 0 if ok else max(1, math.ceil(round((1 - tokens) * self.every, 3)))
