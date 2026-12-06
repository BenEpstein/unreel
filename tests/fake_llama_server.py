import argparse
import base64
import io
import json
import mmap
import os
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from PIL import Image

prompt_cache: list[bytes] = []
PAGE = 16384
LATER_ANSWERED = threading.Event()
WAIT_FOR_LATER_S = 5
# Long enough for the reader to finish frame 1 before frame 0 answers.
AFTER_LATER_S = 1


def frame_of(body: bytes) -> int:
    url = json.loads(body)["messages"][0]["content"][0]["image_url"]["url"]
    with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as image:
        shade = image.convert("L").getpixel((image.width * 3 // 4, image.height // 2))
    assert isinstance(shade, int)
    return int(shade > 120)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.answer({"data": [{"id": args.alias}]} if self.path == "/v1/models" else {"status": "ok"})

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.headers["Authorization"] != f"Bearer {os.environ['LLAMA_API_KEY']}":
            self.send_error(401, "no key or another key")
            return
        if args.cache_ram != 0:
            prompt_cache.append(os.urandom(args.state_mb * 1024 * 1024))
        content = "<p>שלום</p>"
        if args.later_frame_first:
            frame = frame_of(body)
            if frame == 0:
                if not LATER_ANSWERED.wait(WAIT_FOR_LATER_S):
                    self.send_error(503, "frame 1 never came while frame 0 waited")
                    return
                time.sleep(AFTER_LATER_S)
            content = f'<div data-bbox="0 0 1000 1000" data-label="Text"><p>frame {frame}</p></div>'
        message = {"role": "assistant", "content": content}
        self.answer({"choices": [{"index": 0, "message": message, "finish_reason": "stop"}]})
        if args.later_frame_first and frame == 1:
            LATER_ANSWERED.set()

    def answer(self, body: dict[str, object]) -> None:
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: object) -> None:
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--alias", required=True)
    parser.add_argument("--state-mb", type=int, required=True)
    parser.add_argument("--cache-ram", type=int, default=8192)
    parser.add_argument("-m", dest="model", type=Path, required=True)
    parser.add_argument("--load-mode", default="auto")
    parser.add_argument("--no-ui", action="store_true", required=True)
    # Holds frame 0 until frame 1 is answered, so only a reader with 2 frames in flight gets both.
    parser.add_argument("--later-frame-first", action="store_true")
    args, _ = parser.parse_known_args()
    weights: bytes | mmap.mmap
    with args.model.open("rb") as file:
        if args.load_mode == "none":
            weights = file.read()
        else:
            weights = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)
            # The real server reads every weight for each token, so the whole mapped model is resident.
            sum(weights[at] for at in range(0, len(weights), PAGE))
    # Not http.server's, which looks up the name of 127.0.0.1 as it binds: 35 s on GitHub's macOS runner.
    serving = socketserver.ThreadingTCPServer if args.later_frame_first else socketserver.TCPServer
    serving(("127.0.0.1", args.port), Handler).serve_forever()
