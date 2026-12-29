import argparse
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from ..machine import unwind_on_sigterm
from .models import NOT_SURYA_ANSWER

CHECKPOINT = "datalab-to/surya-ocr-2.5"
LOG_TAIL = 200
CONTEXT = 16384
# Surya 2.5 writes block and box coordinates as tokens like <|404|>. A decode that goes wrong on a dense frame
# leaves them in the text, where they are never words on screen.
FORMAT_TOKEN = re.compile(r"<\|[^|<>]*\|>")
BLOCK_TAGS = ["p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "pre", "caption"]


def main() -> None:
    parser = argparse.ArgumentParser(prog="unreel.model.surya_child")
    parser.add_argument("--server", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--mmproj", type=Path, required=True)
    parser.add_argument("--frames", type=Path, required=True)
    parser.add_argument("--server-log", type=Path, required=True)
    parser.add_argument("--startup-limit", type=float, required=True)
    parser.add_argument("--frames-at-once", type=int, required=True)
    args = parser.parse_args()
    unwind_on_sigterm()
    # urllib and httpx send even 127.0.0.1 through a proxy set in the environment or in macOS's network settings.
    os.environ["NO_PROXY"] = os.environ["no_proxy"] = "*"

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    # Any process of the Mac reaches the port, so the server answers only this read, by a key made for it.
    key = secrets.token_urlsafe()
    server = _start_server_in_this_group(args, port, key)
    # The server is killed before the pool is left, so a frame still in flight when one failed is not read to its end.
    with ThreadPoolExecutor(max_workers=args.frames_at_once) as pool:
        try:
            _wait_until_up(server, url, args.server_log, args.startup_limit)
            # surya reads its settings from the environment once, when it is first imported.
            os.environ["SURYA_INFERENCE_URL"] = f"{url}/v1"
            os.environ["SURYA_INFERENCE_API_KEY"] = key
            os.environ["DISABLE_TQDM"] = "true"
            from PIL import Image
            from surya.inference import SuryaInferenceManager
            from surya.recognition import RecognitionPredictor

            # Started here, as surya's lazy start on the first frame is not safe from two threads at once.
            manager = SuryaInferenceManager("llamacpp", lazy=False)
            answers = EveryAnswer(manager, server, args.server_log)
            read = RecognitionPredictor(answers)

            def frame_line(frame: Path) -> str:
                with Image.open(frame) as opened:
                    image = opened.convert("RGB")
                page = answers.page(read, image)
                width, height = image.size
                blocks = [
                    {
                        "box": [
                            round(at / side * 1000) for at, side in zip(block.bbox, (width, height) * 2, strict=True)
                        ],
                        "lines": lines(block.html),
                    }
                    for block in sorted(page.blocks, key=lambda b: b.reading_order)
                ]
                return json.dumps({"file": frame.name, "blocks": blocks}, ensure_ascii=False)

            for line in pool.map(frame_line, sorted(args.frames.glob("*.jpg"))):
                print(line, flush=True)
        finally:
            server.kill()
            server.wait()


def _start_server_in_this_group(args: argparse.Namespace, port: int, key: str) -> subprocess.Popen[bytes]:
    # close_fds=False hands it the machine lock, which keeps the next job out while it lives.
    with args.server_log.open("wb") as log:
        return subprocess.Popen(
            [
                args.server,
                "-m",
                args.model,
                "--mmproj",
                args.mmproj,
                "-ngl",
                "99",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                # With --parallel given, llama-server splits --ctx-size evenly between the slots.
                "--parallel",
                str(args.frames_at_once),
                "--ctx-size",
                str(args.frames_at_once * CONTEXT),
                "--alias",
                CHECKPOINT,
                "--jinja",
                "--special",
                # By default llama-server keeps each finished prompt's KV state in RAM, up to 8 GiB. Every frame is
                # a new image, so nothing is reused and its memory grew about 54 MB a frame.
                "--cache-ram",
                "0",
                # A mapped model is clean memory, which the footprint the guard reads leaves out.
                "--load-mode",
                "none",
                # Upstream's build serves a chat app on its port by default.
                "--no-ui",
            ],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            close_fds=False,
            # llama-server takes LLAMA_ARG_* variables as option defaults, some of which open tools on its port.
            env={name: value for name, value in os.environ.items() if not name.startswith("LLAMA_ARG_")}
            | {"LLAMA_API_KEY": key},
        )


class EveryAnswer:
    """surya turns a request that failed into an empty answer and reads the page as blank, so any failed answer
    ends the read here instead. A whole frame's answer with text but no Surya block, on a frame that is not blank,
    has surya read the frame again block by block with the same model: a frame that comes back with no text from
    that too is a model that does not write Surya's format, which surya would keep as a blank frame."""

    def __init__(self, manager: Any, server: subprocess.Popen[bytes], log: Path) -> None:
        self.manager, self.server, self.log = manager, server, log
        self._frame = threading.local()

    def page(self, read: Any, image: Any) -> Any:
        self._frame.unparsed = None
        page = read([image], full_page=True)[0]
        if self._frame.unparsed is not None and not any(lines(block.html) for block in page.blocks):
            print(f"an answer with no block of Surya's: {self._frame.unparsed[:LOG_TAIL]!r}", file=sys.stderr)
            sys.exit(NOT_SURYA_ANSWER)
        return page

    def generate(self, batch: list[Any]) -> list[Any]:
        from surya.common.blank import is_blank_region
        from surya.inference.parsers import parse_full_page_html
        from surya.inference.schema import PROMPT_TYPE_HIGH_ACCURACY_BBOX

        answers: list[Any] = self.manager.generate(batch)
        failed = sum(answer.error for answer in answers)
        if failed or self.server.poll() is not None:
            sys.exit(f"{failed} of {len(answers)} answers from llama-server failed: {_tail(self.log)}")
        for asked, answer in zip(batch, answers, strict=True):
            whole_frame = asked.prompt_type == PROMPT_TYPE_HIGH_ACCURACY_BBOX and bool(answer.raw.strip())
            if whole_frame and _unparsed(parse_full_page_html, answer.raw) and not is_blank_region(asked.image):
                self._frame.unparsed = answer.raw
        return answers


def _unparsed(parse: Any, raw: str) -> bool:
    try:
        return not parse(raw)
    except Exception:
        return True


def _tail(log: Path) -> str:
    return log.read_text(errors="replace")[-LOG_TAIL:]


def _wait_until_up(server: subprocess.Popen[bytes], url: str, log: Path, limit_s: float) -> None:
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        if server.poll() is not None:
            sys.exit(f"llama-server exited with {server.returncode}: {_tail(log)}")
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=2) as answer:
                if answer.status == 200:
                    return
        except OSError:
            pass
        time.sleep(0.5)
    sys.exit(f"llama-server was not up after {limit_s:g} s: {_tail(log)}")


def lines(html: str) -> list[str]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(BLOCK_TAGS):
        tag.append("\n")
    for cell in soup.find_all(["td", "th"]):
        cell.append(" ")
    found = [FORMAT_TOKEN.sub("", line).strip() for line in soup.get_text().split("\n")]
    return [line for line in found if line]


if __name__ == "__main__":
    main()
