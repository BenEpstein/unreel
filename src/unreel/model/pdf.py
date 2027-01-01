import json
import sys
from pathlib import Path

import pypdfium2

OWN_TEXT_CHARACTERS = 20
LONGEST_SIDE = 10000


def _lines(page: pypdfium2.PdfPage) -> list[str]:
    lines = [line.strip() for line in page.get_textpage().get_text_range().splitlines() if line.strip()]
    return lines if sum(c.isalnum() for line in lines for c in line) >= OWN_TEXT_CHARACTERS else []


def main(pdf: Path, prefix: str, side: int, most: int, most_characters: int) -> None:
    document = pypdfium2.PdfDocument(pdf)
    read: list[list[str]] = []
    characters = 0
    if len(document) <= most:
        for n, page in enumerate(document, start=1):
            lines = _lines(page)
            characters += sum(len(line) for line in lines)
            if characters > most_characters:
                break
            read.append(lines)
            if not lines:
                short, long = sorted(page.get_size())
                scale = min(side / short, LONGEST_SIDE / long)
                page.render(scale=scale).to_pil().convert("RGB").save(f"{prefix}{n}.jpg", quality=95)
    print(json.dumps({"pages": len(document), "characters": characters, "lines": read}, ensure_ascii=False))


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5]))
