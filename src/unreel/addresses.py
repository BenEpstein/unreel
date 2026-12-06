import ipaddress
import os
import re
import socket
import struct
import subprocess
import sys
from typing import Any

PRIVATE_EXIT = 88
NEEDS_AN_OUTSIDE_PROGRAM = "needs a program outside yt-dlp to download"
PROXIES = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
# NAT64, the old IPv4 compatible form and a mapped address carry an IPv4 address in their last 4 bytes. Python's
# own checks read the mapped one alone.
CARRIES_IPV4 = [ipaddress.ip_network(net) for net in ("64:ff9b::/96", "::/96", "::ffff:0:0/96")]
INTERFACE_ADDRESS = re.compile(r"\s+inet6? (\S+?)(?:%\S+)?(?: --> \S+)? (?:netmask 0x([0-9a-f]+)|prefixlen (\d+))\b.*")

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def own_networks(ifconfig: str) -> list[Network]:
    """The networks this Mac is on, its own global IPv6 addresses' among them, from `ifconfig`'s output."""
    networks = []
    for line in ifconfig.splitlines():
        if not re.match(r"\s+inet6? ", line):
            continue
        if not (found := INTERFACE_ADDRESS.fullmatch(line)):
            raise ValueError(f"unreel cannot read this interface address of ifconfig's: {line.strip()}")
        bits = bin(int(found[2], 16)).count("1") if found[2] else int(found[3])
        networks.append(ipaddress.ip_network(f"{found[1]}/{bits}", strict=False))
    return networks


def is_public(ip: str, own: list[Network]) -> bool:
    address = ipaddress.ip_address(ip)
    if any(address in carrier for carrier in CARRIES_IPV4):
        address = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address.is_global and not address.is_multicast and not any(address in network for network in own)


def refuse_private() -> None:
    """In yt-dlp's process: every host lookup and every connection, Python's and libcurl's, reaches a public address
    that is no network of this Mac, and only yt-dlp's own downloaders download. A refusal ends the process at once,
    since yt-dlp's readers take most errors of a request for a page to skip."""
    # yt-dlp's Python readers take --proxy "", and libcurl reads these. A proxy would look the site's host up itself.
    for name in PROXIES:
        os.environ.pop(name, None)
    own = own_networks(subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, check=True).stdout)

    def refuse(ip: str, host: str | None = None) -> None:
        if not is_public(ip, own):
            named = f"{host} at {ip}" if host and host != ip else ip
            sys.stderr.write(
                f"\nunreel refuses {named}: that is an address of this Mac or a network it is on, "
                "and a link reaches public addresses only\n"
            )
            sys.stderr.flush()
            os._exit(PRIVATE_EXIT)

    _refuse_in_python(refuse)
    _refuse_in_curl(refuse)
    _download_natively()


def _refuse_in_python(refuse: Any) -> None:
    getaddrinfo = socket.getaddrinfo
    sockets: Any = socket.socket
    connect, connect_ex = sockets.connect, sockets.connect_ex

    def lookup(host: str | bytes | None, *args: Any, **kwargs: Any) -> Any:
        found = getaddrinfo(host, *args, **kwargs)
        for *_, address in found:
            refuse(str(address[0]), host.decode() if isinstance(host, bytes) else str(host))
        return found

    def checked(original: Any) -> Any:
        def to(sock: socket.socket, address: Any) -> Any:
            try:
                ip = str(ipaddress.ip_address(address[0] if isinstance(address, tuple) else ""))
            except ValueError:
                raise OSError(f"yt-dlp connects only to an address it looked up, not to {address!r}") from None
            refuse(ip)
            return original(sock, address)

        return to

    socket.getaddrinfo = lookup
    sockets.connect, sockets.connect_ex = checked(connect), checked(connect_ex)


def _refuse_in_curl(refuse: Any) -> None:
    # curl_cffi's libcurl looks hosts up and follows redirects in C, and asks CURLOPT_OPENSOCKETFUNCTION for each
    # socket it connects. curl_cffi's own setopt takes no such callback, so its C setopt gets it.
    from curl_cffi import Curl, CurlOpt, ffi, lib
    from curl_cffi.aio import CURL_SOCKET_BAD

    def checked(_: Any, __: int, address: Any) -> int:
        # struct curl_sockaddr: family, socktype, protocol and addrlen as 4 byte ints, then the sockaddr.
        start = ffi.cast("char *", address)
        family, kind, protocol, size = struct.unpack("=4i", ffi.buffer(start, 16))
        sockaddr = ffi.buffer(start + 16, size)[:]
        if family not in (socket.AF_INET, socket.AF_INET6):
            raise ValueError(f"libcurl asked for a socket of family {family}, which reaches no site")
        refuse(socket.inet_ntop(family, sockaddr[4:8] if family == socket.AF_INET else sockaddr[8:24]))
        return socket.socket(family, kind, protocol).detach()

    open_socket = ffi.callback("int(void *, int, void *)", checked, error=CURL_SOCKET_BAD)

    def guard(curl: Any) -> None:
        if lib._curl_easy_setopt(curl._curl, CurlOpt.OPENSOCKETFUNCTION, ffi.cast("void *", open_socket)):
            raise RuntimeError("libcurl took no CURLOPT_OPENSOCKETFUNCTION, so unreel cannot check its addresses")

    curls: Any = Curl
    init, reset = curls.__init__, curls.reset

    def guarded_init(curl: Any, *args: Any, **kwargs: Any) -> None:
        init(curl, *args, **kwargs)
        guard(curl)

    def guarded_reset(curl: Any) -> None:
        reset(curl)
        guard(curl)

    curls.__init__, curls.reset = guarded_init, guarded_reset


def _download_natively() -> None:
    # --downloader native leaves these: ffmpeg when yt-dlp's own HLS reader cannot read a stream, and rtmpdump.
    from yt_dlp.downloader.external import ExternalFD
    from yt_dlp.downloader.rtmp import RtmpFD

    def refuse(fd: Any, filename: str, info_dict: dict[str, Any]) -> bool:
        fd.report_error(
            f"the {info_dict.get('protocol')} stream {NEEDS_AN_OUTSIDE_PROGRAM}, "
            "and unreel cannot check the addresses it looks up"
        )
        return False

    ExternalFD.real_download = RtmpFD.real_download = refuse
