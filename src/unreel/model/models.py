import hashlib
import json
import re
import struct
import urllib.parse
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import NotRequired, TypedDict, overload

from .. import machine
from ..settings import Settings
from ..store import Failure, write_json
from .guard import MB, Job
from .pins import (
    DEFAULT,
    DEFAULTS,
    HF,
    SPEECH_ROLES,
    VISION,
    Address,
    Model,
    Pin,
    Role,
    SpeechRole,
    Vision,
    address,
    flag,
    local,
    setting,
)

HF_ANSWER_S = 60
HEADER_BYTES = 256
WHISPER_HEADER_BYTES = 8
# whisper.cpp's GGML_FILE_MAGIC, 0x67676d6c, as its loader reads it: a little endian uint32.
GGML = b"lmgg"
GGUF = b"GGUF"
# whisper.cpp's own rule: a model is multilingual when its vocabulary has 51865 tokens or more.
MULTILINGUAL_VOCAB = 51865
NOT_SURYA_ANSWER = 3
# Surya 2.5's GGUF names no Surya: its architecture is the one thing its header says that the Surya engine needs.
SURYA_ARCHITECTURE = "qwen35"
# gguf-py's writer, which llama.cpp's converters use, writes general.architecture as the first key.
FIRST_KEY = b"general.architecture"
GGUF_STRING = 8
GGUF_KEYS_AT = 24
MMPROJ = "mmproj"
COMMIT = re.compile(r"[0-9a-f]{40}")


class MmprojEntry(TypedDict):
    path: str
    sha256: str
    size: int


class Entry(TypedDict):
    revision: str | None
    sha256: str
    size: int
    mmproj: NotRequired[MmprojEntry]


def with_models(settings: Settings, values: dict[Role, str]) -> Settings:
    return replace(
        settings,
        speech_model=values.get("speech", settings.speech_model),
        hebrew_speech_model=values.get("hebrew_speech", settings.hebrew_speech_model),
        screen_model=values.get("screen", settings.screen_model),
        hebrew_screen_model=values.get("hebrew_screen", settings.hebrew_screen_model),
    )


def uses_screen_model(settings: Settings) -> bool:
    return settings.with_hebrew or settings.screen_model != VISION


def manifest_file(settings: Settings) -> Path:
    return settings.models / "models.json"


def manifest(settings: Settings) -> dict[str, Entry]:
    file = manifest_file(settings)
    pinned: dict[str, Entry] = json.loads(file.read_text()) if file.exists() else {}
    return pinned


def pinned(settings: Settings, role: Role, value: str, entry: Entry) -> Model:
    where = address(value)
    mmproj = entry.get("mmproj")
    if (role in SPEECH_ROLES) == (mmproj is not None):
        raise Failure(
            "not_set_up",
            f"{setting(role)} = {value} is set up as a {'screen' if mmproj else 'speech'} model: "
            f"`{machine.command()} setup {flag(role)} default` goes back to the default",
        )
    if isinstance(where, Path):
        projector = local(Path(mmproj["path"]), mmproj["sha256"], mmproj["size"]) if mmproj else None
        return local(where, entry["sha256"], entry["size"], projector)
    if (revision := entry["revision"]) is None:
        raise Failure("not_set_up", f"{manifest_file(settings)} names no revision for {value}: set it up again")
    beside = (
        Pin(where.owner, where.repo, mmproj["path"], revision, mmproj["sha256"], mmproj["size"]) if mmproj else None
    )
    return Pin(where.owner, where.repo, where.path, revision, entry["sha256"], entry["size"], beside).at(
        settings.models
    )


@overload
def model(settings: Settings, role: SpeechRole) -> Model: ...
@overload
def model(settings: Settings, role: Role) -> Model | Vision: ...
def model(settings: Settings, role: Role) -> Model | Vision:
    value = getattr(settings, setting(role))
    if value == VISION:
        return VISION
    if role in DEFAULTS and value == DEFAULTS[role].address:
        return DEFAULTS[role].at(settings.models)
    if (pins := manifest(settings).get(value)) is None:
        raise Failure(
            "not_set_up",
            f"{setting(role)} = {value} is not set up: run `{machine.command()} setup {flag(role)} {value}`",
        )
    return pinned(settings, role, value, pins)


def file_sha256(file: Path) -> str:
    with file.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fix(role: Role, found: Model) -> str:
    if found.url is not None:
        return f"{machine.command()} setup"
    return f"{machine.command()} setup {flag(role)} {found.file if found.file.exists() else DEFAULT}"


def present(settings: Settings, role: SpeechRole) -> Model:
    found = model(settings, role)
    if not found.file.exists():
        raise Failure("not_set_up", f"{found.file} is missing, run `{fix(role, found)}`")
    return found


def loaded(job: Job, role: SpeechRole) -> Model:
    return verified(job, role, model(job.settings, role))


def verified(job: Job, role: Role, found: Model) -> Model:
    for file in (found, *([found.mmproj] if found.mmproj else [])):
        checked(job, file, fix(role, found))
    return found


def checked(job: Job, found: Model, fix: str) -> Model:
    if found.file not in job.models_checked:
        if not found.file.exists():
            raise Failure("not_set_up", f"{found.file} is missing, run `{fix}`")
        if file_sha256(found.file) != found.sha256:
            raise Failure("not_set_up", f"{found.file.name} changed since setup pinned it, run `{fix}`")
        job.models_checked.add(found.file)
    return found


def refuse_too_big(settings: Settings, role: Role, value: str, size: int) -> None:
    named = "memory_limit_mb" if role in SPEECH_ROLES else "screen_model_memory_limit_mb"
    if size > (limit := getattr(settings, named)) * MB:
        raise SystemExit(
            f"{value} is {size // MB} MB, bigger than {named}, {limit} MB, that the {role} role runs under. "
            f"Raise it with `{machine.command()} settings set {named} <mb>` first"
        )


def refuse_unfit(role: Role, head: bytes, what: str) -> None:
    if role in SPEECH_ROLES:
        _refuse_unfit_for_speech(role, head, what)
    elif (found := architecture(head)) != SURYA_ARCHITECTURE:
        named = f"a GGUF model of architecture {found}" if found else "no GGUF model llama.cpp wrote"
        raise SystemExit(
            f"{what} is {named}, and the {role} role needs a Surya model, a GGUF of architecture {SURYA_ARCHITECTURE}"
        )


def architecture(head: bytes) -> str | None:
    if head[:4] != GGUF:
        return None
    try:
        (key_length,) = struct.unpack_from("<Q", head, GGUF_KEYS_AT)
        at = GGUF_KEYS_AT + 8 + key_length
        kind, length = struct.unpack_from("<IQ", head, at)
    except struct.error:
        return None
    key, value = head[GGUF_KEYS_AT + 8 : at], head[at + 12 : at + 12 + length]
    if key != FIRST_KEY or kind != GGUF_STRING or len(value) != length:
        return None
    return value.decode(errors="replace")


def one_mmproj(names: list[str], model_path: str, where: str) -> str:
    found = [n for n in names if MMPROJ in n.rpartition("/")[2] and n.endswith(".gguf") and n != model_path]
    if len(found) != 1:
        raise SystemExit(
            f"{where} holds {len(found)} {MMPROJ} files beside {model_path}, {found}: a Surya model needs exactly one"
        )
    return found[0]


def _refuse_unfit_for_speech(role: Role, head: bytes, what: str) -> None:
    if head[:4] == GGUF:
        raise SystemExit(f"{what} is a GGUF file, and the {role} role needs a whisper.cpp ggml model")
    if head[:4] != GGML or len(head) < WHISPER_HEADER_BYTES:
        raise SystemExit(f"{what} is not a whisper.cpp ggml model, which the {role} role needs")
    if (vocab := struct.unpack_from("<i", head, 4)[0]) < MULTILINGUAL_VOCAB:
        raise SystemExit(
            f"{what} is English only, a vocabulary of {vocab}: the {role} role must detect the language, so it "
            f"needs a multilingual model, {MULTILINGUAL_VOCAB} or more"
        )


def _hf(path: str) -> bytes:
    with urllib.request.urlopen(f"{HF}/api/models/{path}", timeout=HF_ANSWER_S) as answer:
        body: bytes = answer.read()
    return body


def resolve(where: Address, *, with_mmproj: bool) -> Pin:
    repo = f"{where.owner}/{where.repo}"
    revision = where.revision or "main"
    mmproj = None
    if with_mmproj or not COMMIT.fullmatch(revision):
        info = json.loads(_hf(f"{repo}/revision/{urllib.parse.quote(revision, safe='')}"))
        revision = info["sha"]
        if with_mmproj:
            names = [sibling["rfilename"] for sibling in info["siblings"]]
            mmproj = one_mmproj(names, where.path, f"{repo} at {revision[:7]}")
    return _pin(where, revision, mmproj)


def _pin(where: Address, revision: str, mmproj: str | None) -> Pin:
    repo = f"{where.owner}/{where.repo}"
    paths = [where.path, *([mmproj] if mmproj else [])]
    asked = urllib.parse.urlencode({"paths": paths}, doseq=True).encode()
    with urllib.request.urlopen(
        urllib.request.Request(f"{HF}/api/models/{repo}/paths-info/{revision}", data=asked), timeout=HF_ANSWER_S
    ) as answer:
        found = {file["path"]: file for file in json.load(answer)}
    pins = []
    for path in paths:
        if path not in found:
            raise SystemExit(f"{repo} has no file {path} at {revision}")
        if "lfs" not in found[path]:
            raise SystemExit(f"{repo}/{path} is not stored as a large file, so Hugging Face names no sha256 for it")
        lfs = found[path]["lfs"]
        pins.append(Pin(where.owner, where.repo, path, revision, lfs["oid"], lfs["size"]))
    return pins[0]._replace(mmproj=pins[1] if mmproj else None)


def header_of(url: str) -> bytes:
    with urllib.request.urlopen(
        urllib.request.Request(url, headers={"Range": f"bytes=0-{HEADER_BYTES - 1}"}), timeout=HF_ANSWER_S
    ) as answer:
        head: bytes = answer.read(HEADER_BYTES)
    return head


def entry(settings: Settings, chosen: Model) -> Entry:
    hf = settings.models / "hf"
    revision = chosen.file.relative_to(hf).parts[2] if chosen.url else None
    pinned: Entry = {"revision": revision, "sha256": chosen.sha256, "size": chosen.size}
    if mmproj := chosen.mmproj:
        path = "/".join(mmproj.file.relative_to(hf).parts[3:]) if mmproj.url else str(mmproj.file)
        pinned["mmproj"] = {"path": path, "sha256": mmproj.sha256, "size": mmproj.size}
    return pinned


def save_pins(settings: Settings, value: str, chosen: Model) -> None:
    settings.models.mkdir(parents=True, exist_ok=True)
    write_json(manifest_file(settings), manifest(settings) | {value: entry(settings, chosen)})
