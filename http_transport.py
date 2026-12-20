"""Direct HTTP transport for loopback and local-network Qanun traffic.

Windows proxy/VPN settings can intercept ``urllib.request.urlopen`` even for
``127.0.0.1`` and private LAN addresses. A healthy local Qanun server would
then look unreachable. Every Qanun HTTP call therefore uses one shared opener
with an empty ``ProxyHandler``.
"""

from __future__ import annotations

from urllib.request import ProxyHandler, build_opener


# An empty mapping explicitly disables environment/system proxy discovery.
DIRECT_OPENER = build_opener(ProxyHandler({}))


def open_direct(request_or_url, timeout=None):
    """Open a Qanun HTTP request without consulting system proxy settings."""
    if timeout is None:
        return DIRECT_OPENER.open(request_or_url)
    return DIRECT_OPENER.open(request_or_url, timeout=timeout)


__all__ = ["DIRECT_OPENER", "open_direct"]
