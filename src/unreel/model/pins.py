import re
import urllib.parse
from pathlib import Path
from typing import Literal, NamedTuple, get_args

SpeechRole = Literal["speech", "hebrew_speech"]
ScreenRole = Literal["screen", "hebrew_screen"]
Role = SpeechRole | ScreenRole
SPEECH_ROLES: tuple[SpeechRole, ...] = get_args(SpeechRole)
ROLES: tuple[Role, ...] = (*SPEECH_ROLES, *get_args(ScreenRole))
Vision = Literal["apple-vision"]
VISION: Vision = "apple-vision"
HF = "https://huggingface.co"
DEFAULT = "default"
ADDRESS = re.compile(r"([\w.-]+)/([\w.-]+)/([\w.-]+(?:/[\w.-]+)*)(?:@([\w.-]+))?")


def setting(role: Role) -> str:
    return f"{role}_model"


def flag(role: Role) -> str:
    return f"--{role.replace('_', '-')}-model"


class Address(NamedTuple):
    owner: str
    repo: str
    path: str
    revision: str | None


def address(value: str) -> Address | Path:
    if value.startswith(("/", "~")):
        return Path(value).expanduser()
    found = ADDRESS.fullmatch(value)
    if found is None or any(part in (".", "..") for part in (*value.partition("@")[0].split("/"), found[4])):
        raise ValueError(f"{value!r} is not owner/repo/file, owner/repo/file@revision or a full path")
    owner, repo, path, revision = found.groups()
    return Address(owner, repo, path, revision)


def is_model(value: str) -> bool:
    try:
        address(value)
    except ValueError:
        return False
    return True


class Model(NamedTuple):
    file: Path
    url: str | None
    sha256: str
    size: int
    name: str
    mmproj: "Model | None" = None


def local(file: Path, sha256: str, size: int, mmproj: Model | None = None) -> Model:
    return Model(file, None, sha256, size, f"{file.name}@{sha256[:8]}", mmproj)


class Pin(NamedTuple):
    owner: str
    repo: str
    path: str
    revision: str
    sha256: str
    size: int
    mmproj: "Pin | None" = None

    @property
    def address(self) -> str:
        return f"{self.owner}/{self.repo}/{self.path}@{self.revision}"

    @property
    def url(self) -> str:
        return f"{HF}/{self.owner}/{self.repo}/resolve/{self.revision}/{urllib.parse.quote(self.path)}"

    def at(self, models: Path) -> Model:
        return Model(
            models / "hf" / self.owner / self.repo / self.revision / self.path,
            self.url,
            self.sha256,
            self.size,
            f"{self.owner}/{self.repo}/{self.path}@{self.revision[:7]}",
            self.mmproj.at(models) if self.mmproj else None,
        )


SURYA_REPO = ("datalab-to", "surya-ocr-2.5-gguf")
SURYA_REVISION = "eb78671ae9af9bdddfac2e25507c55337b6098e2"
SURYA_MMPROJ = Pin(
    *SURYA_REPO,
    "surya-2.5-mmproj.gguf",
    SURYA_REVISION,
    "f245dbf784cf73683a273a37fefae0d0d7983b083a5d2fecf9309476f861f659",
    207_345_920,
)
SURYA = Pin(
    *SURYA_REPO,
    "surya-2.5.gguf",
    SURYA_REVISION,
    "45fa3e587cf5a475f06e949fbe40e67b759dbcee1830e7effbcb172445d4b6bf",
    1_180_178_976,
    SURYA_MMPROJ,
)
DEFAULTS: dict[Role, Pin] = {
    "speech": Pin(
        "ggerganov",
        "whisper.cpp",
        "ggml-large-v3-turbo.bin",
        "5359861c739e955e79d9a303bcbc70fb988958b1",
        "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69",
        1_624_555_275,
    ),
    "hebrew_speech": Pin(
        "ivrit-ai",
        "whisper-large-v3-turbo-ggml",
        "ggml-model.bin",
        "2130c78e4a9cb4914cc4df91a1c3031407789705",
        "c8090411113357097bfafc2b8e228ec1639fa7f5fe4ecb5d054ac0ccef8641b1",
        1_624_555_275,
    ),
    "hebrew_screen": SURYA,
}
VAD = Pin(
    "ggml-org",
    "whisper-vad",
    "ggml-silero-v5.1.2.bin",
    "9ffd54a1e1ee413ddf265af9913beaf518d1639b",
    "29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf",
    885_098,
)
# The check's model key hashes these files in this order, as main kept it.
EVERY_DEFAULT = (DEFAULTS["speech"], DEFAULTS["hebrew_speech"], VAD, SURYA, SURYA_MMPROJ)


def default(role: Role) -> str:
    return VISION if role == "screen" else DEFAULTS[role].address
