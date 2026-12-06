import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import SplitResult, parse_qsl, urlencode, urlsplit, urlunsplit

from .sites import INSTAGRAM, bare, site_for

TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|igsh|igshid|si|stkn)$")


SourceType = Literal["file", "video", "image", "pdf", "image post", "carousel", "text post"]


@dataclass(frozen=True)
class Source:
    id: str
    kind: Literal["url", "file"]
    ref: str


def is_instagram_host(host: str) -> bool:
    host = host.rstrip(".").lower()
    return any(host == end or host.endswith(f".{end}") for end in INSTAGRAM.hosts)


def is_instagram(url: str) -> bool:
    return is_instagram_host(urlsplit(url.strip()).hostname or "")


def site_of(url: str) -> str:
    return "instagram.com" if is_instagram(url) else bare(urlsplit(url.strip()).hostname or "")


def without_login(url: str) -> str:
    return re.sub(r"//[^/@]*@", "//", url.strip(), count=1)


def _split(url: str) -> SplitResult:
    try:
        return urlsplit(url.strip())
    except ValueError as error:
        raise SystemExit(f"refused {without_login(url)}: it is not a link: {error}") from None


def canonical_url(url: str) -> str:
    parts = _split(url)
    site = site_for(parts.hostname or "")
    if post := site.post(parts):
        return post
    host = site.home or parts.netloc.rpartition("@")[2].lower()
    kept = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not TRACKING.match(k) and k not in site.tracking
    ]
    route = parts.fragment if parts.fragment.startswith(("/", "!")) else ""
    return urlunsplit((parts.scheme.lower(), host, parts.path, urlencode(kept), route))


def refusal(url: str) -> str | None:
    parts = urlsplit(url.strip())
    if why := site_for(parts.hostname or "").refused(parts):
        return f"refused {canonical_url(url)}: {why}"
    return None


def is_url(arg: str) -> bool:
    return re.match(r"\s*https?://", arg, re.IGNORECASE) is not None


def source_for(arg: str) -> Source:
    if "@" in _split(arg).netloc:
        raise SystemExit(
            f"refused {canonical_url(arg)}: the link carries a user name or password, which the record would "
            "keep and the site would get as a login. unreel fetches logged out, so send the link without them"
        )
    if is_url(arg):
        if why := refusal(arg):
            raise SystemExit(why)
        url = canonical_url(arg)
        return Source(_short(hashlib.sha256(url.encode())), "url", url)
    path = Path(arg).expanduser().resolve()
    if not path.is_file():
        raise SystemExit(f"not a URL and not a file: {arg}")
    with path.open("rb") as f:
        return Source(_short(hashlib.file_digest(f, "sha256")), "file", str(path))


def _short(unreel: "hashlib._Hash") -> str:
    return unreel.hexdigest()[:16]
