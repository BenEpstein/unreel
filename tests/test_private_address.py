import ipaddress
import json
import os
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler
from threading import Thread
from types import SimpleNamespace

import pytest
from local_server import LocalServer

from unreel.addresses import PRIVATE_EXIT, is_public, own_networks
from unreel.fetch import info, media
from unreel.model.guard import Job
from unreel.settings import Settings
from unreel.store import Failure, Record

VIDEO = (200, {"Content-Type": "video/mp4"}, b"\0\0\0\x18ftypmp42")
# Made up, in the shape macOS prints: a loopback, a home network with its global IPv6 prefix, and a tunnel.
IFCONFIG = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
\tinet6 ::1 prefixlen 128
\tinet6 fe80::1%lo0 prefixlen 64 scopeid 0x1
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\toptions=6460<TSO4,TSO6,CHANNEL_IO,PARTIAL_CSUM,ZEROINVERT_CSUM>
\tether 00:11:22:33:44:55
\tinet6 2a00:1111:2222:3300:1:2:3:4 prefixlen 64 autoconf secured
\tinet 192.168.7.20 netmask 0xffffff00 broadcast 192.168.7.255
utun4: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1280
\tinet 100.70.1.2 --> 100.70.1.2 netmask 0xffffffff
"""
OWN = own_networks(IFCONFIG)


def test_the_networks_this_mac_is_on_are_read_from_ifconfig():
    assert [str(network) for network in OWN] == [
        "127.0.0.0/8",
        "::1/128",
        "fe80::/64",
        "2a00:1111:2222:3300::/64",
        "192.168.7.0/24",
        "100.70.1.2/32",
    ]


def test_this_macs_own_ifconfig_reads():
    ifconfig = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, check=True).stdout
    assert ipaddress.ip_network("127.0.0.0/8") in own_networks(ifconfig)


def test_an_interface_address_ifconfig_prints_in_a_new_shape_is_refused_loudly():
    with pytest.raises(ValueError, match=r"inet 10\.0\.0\.1 mask"):
        own_networks("en9: flags=0<> mtu 1500\n\tinet 10.0.0.1 mask 255.0.0.0\n")


@pytest.mark.parametrize(
    "ip, public",
    [
        ("127.0.0.1", False),
        ("10.1.2.3", False),
        ("172.16.0.1", False),
        ("192.168.1.1", False),
        ("169.254.169.254", False),
        ("100.64.0.1", False),
        ("100.100.100.100", False),
        ("0.0.0.0", False),
        ("255.255.255.255", False),
        ("224.0.0.1", False),
        ("239.1.2.3", False),
        ("::1", False),
        ("::", False),
        ("fe80::1", False),
        ("fd7a:115c:a1e0::1", False),
        ("fc00::1", False),
        ("ff02::1", False),
        ("ff0e::1", False),
        ("::ffff:192.168.1.1", False),
        ("::ffff:224.0.0.1", False),
        ("64:ff9b::a00:1", False),
        ("::7f00:1", False),
        ("2a00:1111:2222:3300:aaaa::1", False),
        ("1.2.3.4", True),
        ("8.8.8.8", True),
        ("2606:4700::1111", True),
        ("64:ff9b::808:808", True),
        ("::ffff:8.8.8.8", True),
        ("2a00:1111:2222:3301::1", True),
    ],
)
def test_only_a_global_unicast_address_of_no_network_this_mac_is_on_is_public(ip, public):
    assert is_public(ip, OWN) is public


@pytest.fixture
def site(tmp_path, net):
    pages: dict[str, tuple[int, dict[str, str], bytes]] = {}
    asked: list[str] = []

    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            status, headers, body = pages.get(self.path, (404, {}, b""))
            self.send_response(status)
            for key, value in headers.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    server = LocalServer(("127.0.0.1", 0), Site)
    Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    lock = os.open(tmp_path / "lock", os.O_CREAT | os.O_WRONLY)
    record = Record(Settings(library=tmp_path / "library"), "abc")
    record.folder.mkdir(parents=True)
    record.scratch.mkdir(parents=True)

    def read(url):
        found = info(Job(record, time.monotonic() + 60, lock), url, record.scratch)
        assert net.loaded(), "the test net did not load in yt-dlp's process"
        return found

    def download(found):
        (record.scratch / "info.json").write_text(json.dumps(found))
        return media(Job(record, time.monotonic() + 60, lock), record.scratch, [])

    yield SimpleNamespace(
        port=server.server_port, pages=pages, asked=asked, read=read, download=download, tried=net.tried
    )
    server.shutdown()
    os.close(lock)


@pytest.mark.parametrize(
    "host, named",
    [
        ("127.0.0.1", "127.0.0.1"),
        ("[::1]", "::1"),
        ("localhost", "localhost at 127.0.0.1"),
        ("private.test", "private.test at 10.0.0.1"),
        ("both.test", "both.test at 10.0.0.1"),
    ],
)
def test_a_link_to_an_address_of_this_mac_or_its_network_is_refused_in_its_own_words(site, host, named):
    site.pages["/video.mp4"] = VIDEO
    with pytest.raises(Failure) as refused:
        site.read(f"http://{host}:{site.port}/video.mp4")
    assert refused.value.reason == "private_address"
    assert refused.value.detail.startswith(f"unreel refuses {named}: ")
    assert (site.asked, site.tried()) == ([], [])


@pytest.mark.parametrize("handler", [[], ["--compat-options", "prefer-legacy-http-handler"]])
@pytest.mark.parametrize("to", ["localhost", "10.0.0.1"])
def test_a_public_link_that_redirects_to_a_private_address_is_refused(site, monkeypatch, handler, to):
    from unreel import fetch

    monkeypatch.setattr(fetch, "YTDLP", [*fetch.YTDLP, *handler])
    site.pages["/post"] = (302, {"Location": f"http://{to}:{site.port}/video.mp4"}, b"")
    site.pages["/video.mp4"] = VIDEO
    with pytest.raises(Failure) as refused:
        site.read(f"http://site.test:{site.port}/post")
    assert (refused.value.reason, site.asked, site.tried()) == ("private_address", ["/post"], [])


def test_a_public_link_is_read_directly_past_a_proxy_the_environment_names(site, monkeypatch):
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://proxy.test:9")
    site.pages["/video.mp4"] = VIDEO
    found = site.read(f"http://site.test:{site.port}/video.mp4")
    assert (found["url"], site.asked, site.tried()) == (f"http://site.test:{site.port}/video.mp4", ["/video.mp4"], [])


def saved(url, **fields):
    return {"id": "v", "title": "v", "extractor": "generic", "webpage_url": url, "ext": "mp4", "url": url, **fields}


def test_a_download_whose_media_link_is_a_private_address_is_refused(site):
    site.pages["/video.mp4"] = VIDEO
    with pytest.raises(Failure) as refused:
        site.download(saved(f"http://private.test:{site.port}/video.mp4"))
    assert (refused.value.reason, site.asked, site.tried()) == ("private_address", [], [])


def hls(site, manifest):
    site.pages["/v.m3u8"] = (200, {}, manifest.encode())
    site.pages["/1.ts"] = (200, {}, b"G" * 188)
    return saved(f"http://site.test:{site.port}/v.m3u8", protocol="m3u8")


def test_a_stream_yt_dlp_would_hand_to_ffmpeg_is_downloaded_by_yt_dlp_itself(site):
    file = site.download(hls(site, "#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\n1.ts\n#EXT-X-ENDLIST\n"))
    assert (file.read_bytes(), site.asked) == (b"G" * 188, ["/v.m3u8", "/1.ts"])


@pytest.mark.parametrize(
    "protocol, link, manifest, asked",
    [
        (
            "m3u8",
            "http://site.test:{port}/v.m3u8",
            "#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=k\n#EXTINF:1,\n1.ts\n",
            ["/v.m3u8"],
        ),
        ("rtmp", "rtmp://site.test:{port}/v", "", []),
    ],
)
def test_a_stream_only_a_program_outside_yt_dlp_downloads_is_refused(site, protocol, link, manifest, asked):
    found = {**hls(site, manifest), "url": link.format(port=site.port), "protocol": protocol}
    with pytest.raises(Failure) as refused:
        site.download(found)
    assert refused.value.reason == "unsupported"
    assert f"the {protocol} stream needs a program outside yt-dlp to download" in refused.value.detail
    assert site.asked == asked


# curl_cffi resets a session's handle after each request, so every libcurl request after a session's first is on a
# reset handle.
SKIPS_THE_LOOKUP = {
    "socket": "socket.socket().connect(('127.0.0.1', int(sys.argv[2])))",
    "socket connect_ex": "socket.socket().connect_ex(('127.0.0.1', int(sys.argv[2])))",
    "libcurl": "requests.get(sys.argv[1], impersonate='chrome')",
    "libcurl after a reset": "s = requests.Session(); s.curl.reset(); s.get(sys.argv[1], impersonate='chrome')",
}
SCRIPT = """
import socket, sys
from curl_cffi import requests
from unreel.addresses import refuse_private
refuse_private()
"""


@pytest.mark.parametrize("way", sorted(SKIPS_THE_LOOKUP))
def test_a_connection_that_skips_pythons_lookup_reaches_no_private_address(site, way):
    site.pages["/video.mp4"] = VIDEO
    # A proxy libcurl kept would be refused under its own address.
    env = {"PATH": os.environ["PATH"], "http_proxy": "http://10.9.9.9:9", "ALL_PROXY": "http://10.9.9.9:9"}
    url = f"http://127.0.0.1:{site.port}/video.mp4"
    run = [sys.executable, "-c", SCRIPT + SKIPS_THE_LOOKUP[way], url, str(site.port)]
    done = subprocess.run(run, env=env, capture_output=True, text=True)
    assert (done.returncode, done.stderr.strip(), site.asked) == (
        PRIVATE_EXIT,
        "unreel refuses 127.0.0.1: that is an address of this Mac or a network it is on, "
        "and a link reaches public addresses only",
        [],
    )
