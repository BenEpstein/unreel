import contextlib
import importlib.abc
import ipaddress
import os
import socket
import sys
from pathlib import Path
from typing import Any

SERVED = "1.2.3.4"
NAMES = {
    "site.test": [SERVED],
    "private.test": ["10.0.0.1"],
    "both.test": [SERVED, "10.0.0.1"],
    "localhost": ["127.0.0.1", "::1"],
}


def note(host):
    with Path(os.environ["TRIED"]).open("a") as tried:
        tried.write(f"{host}\n")
    raise OSError(f"the test has no network: {host}")


def addresses(name):
    with contextlib.suppress(ValueError):
        return [str(ipaddress.ip_address(name))]
    return NAMES.get(name) or note(name)


def lookup(host, port, family=0, type=0, proto=0, flags=0):
    found = []
    for ip in addresses(host.decode() if isinstance(host, bytes) else str(host)):
        kind = socket.AF_INET6 if ":" in ip else socket.AF_INET
        if family in (0, kind):
            address = (ip, int(port or 0), 0, 0) if kind == socket.AF_INET6 else (ip, int(port or 0))
            found.append((kind, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address))
    return found


def to_served(sock, address):
    if address[0] != SERVED:
        note(address[0])
    return connect(sock, ("127.0.0.1", address[1]))


def in_c(event, args):
    if event == "socket.getaddrinfo":
        note(args[0])
    if event == "socket.connect" and not (isinstance(args[1], tuple) and args[1][0] == "127.0.0.1"):
        note(args[1])


class NoCurlHandler(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name == "yt_dlp.networking._curlcffi":
            raise ImportError("libcurl resolves hosts in C, past this net")


sockets: Any = socket.socket
connect = sockets.connect
socket.getaddrinfo = lookup
sockets.connect = to_served
sys.meta_path.insert(0, NoCurlHandler())
sys.addaudithook(in_c)
Path(os.environ["TRIED"] + ".on").touch()
