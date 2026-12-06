"""A PDF's pages, read in a process of their own so the guard holds pdfium's memory and time.

`python -m unreel.model.pdf <pdf> <frame prefix> <side> <most pages> <most characters>` prints
`{"pages": n, "characters": c, "lines": [...]}`: when n is no more than the most, each page's own text as its lines,
up to the page whose text takes c past the most characters, left out. A page with too little, as a scanned page, has
none there, and is rendered to `<frame prefix><page>.jpg`, its shorter side `side` px, for the OCR.
"""

import json
import sys
from pathlib import Path

import pypdfium2

# A scanned page often carries a page number or a stamp as text: under this, the page is read by the OCR.
OWN_TEXT_CHARACTERS = 20
# A page of an odd shape, as a long strip, would render past what memory and JPEG hold.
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
