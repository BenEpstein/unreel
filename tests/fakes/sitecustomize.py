"""Loaded by every Python process of a fast end to end run, through PYTHONPATH. Python's host lookup refuses any host
but this Mac, yt-dlp's main answers from a recording instead of the site, and the worker runs as the tests do."""

import socket
import sys
from typing import Any

LOCAL = ("localhost", "127.0.0.1", "::1")


def _no_network(host: str | bytes | None, *args: Any, **kwargs: Any) -> Any:
    name = host.decode() if isinstance(host, bytes) else host
    if name not in LOCAL:
        raise OSError(f"a fast test reaches no network, and this process asked for {name}")
    return _getaddrinfo(host, *args, **kwargs)


_getaddrinfo = socket.getaddrinfo
socket.getaddrinfo = _no_network

if "unreel.fetch" in sys.orig_argv:
    import yt_dlp
    import ytdlp

    yt_dlp.main = ytdlp.main

# A fast test's worker runs at the tests' priority, and the Mac's memory pressure is no test's to wait on.
if "_work" in sys.orig_argv:
    import hashlib

    from unreel import settings as settings_module
    from unreel.model import guard, pins

    settings_module.NICENESS = 0
    guard.headroom_problem = lambda settings: None
    empty = hashlib.sha256(b"").hexdigest()
    pins.DEFAULTS.update(
        {
            role: pin._replace(sha256=empty, mmproj=pin.mmproj and pin.mmproj._replace(sha256=empty))
            for role, pin in pins.DEFAULTS.items()
        }
    )
    pins.VAD = pins.VAD._replace(sha256=empty)
