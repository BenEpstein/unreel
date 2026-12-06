# Get a PDF

A bot hands `unreel '<link>'` a link straight to a PDF file, or `unreel '<file>'` the path of one on this machine. unreel tells it is a PDF by its first bytes and reads it page by page, each page an item: a page with its own text, its text layer, is read from it with no OCR and keeps no picture; a page with none, as a scanned page, is rendered, read by the OCR and kept as a picture. It prints `state` `done`: `metadata.source_type` `pdf` for a link, `file` for a file, an empty transcript with the gap `no audio track: a PDF`.

## Sub-features

- `pdf-text` reads a page's text layer: one line with `item` and `ocr` `text-layer`, no picture.
- `pdf-scanned` reads a page with no text layer by the OCR, and keeps its picture.
- `pdf-file` reads a PDF file and leaves it where it was.

## How to get to it (user POV)

- `unreel '<link or file>'`, then `unreel show '<id>'`.

## Driving it with verify.py

Preconditions:

- A run is open. Neither step asks Instagram anything.

- **PDF link.** Run `verify.py unreel get-pdf link -- 'https://astrobiology.nasa.gov/uploads/filer_public/4a/dd/4adda244-d5bb-4b8b-803a-f76b49a3174f/about_nasa_astrobiology_program-july15.pdf' --wait 120`. Exit 0, `state` `done`, `metadata.screen.ocr` `text-layer`, `metadata.screen.frames_sampled` 2. Run `verify.py check get-pdf <id> --state done --source-type pdf --screen-has 'text-layer:the study of the origin, evolution, distribution' --ocr 'text-layer' --pictures 0 --gap 'a PDF'`. All `PASS`.
- **Scanned PDF file.** Run `verify.py media en-video`. Beside the video it prints is `en-video.png`, the card of known text the video shows. Make a PDF of that card alone, with no text layer: `/usr/bin/sips -s format pdf '<that folder>/en-video.png' --out '<that folder>/card.pdf'`. Run `verify.py unreel get-pdf file -- '<that folder>/card.pdf' --wait 120`. Exit 0, `state` `done`. Run `verify.py check get-pdf <id> --state done --source-type file --screen-has 'apple-vision:elephants' --screen-has '4729' --ocr 'apple-vision' --pictures 1 --gap 'a PDF'`. All `PASS`, and `card.pdf` is still where it was.
- **Show it.** Run `verify.py unreel get-pdf show -- show '<the link id>'`. `transcript` is `[]`. `screen_text` holds one line per page, `item` 1 and 2. `pictures` is `[]`.

## Gotchas

- A page with at least 20 letters or digits of its own is read from them alone, not by the OCR: a scanned page with a page number is read by the OCR, but one with a typed header or stamp of 20 or more is read as that text only.
- A text layer of junk, such as a PDF made with an odd font, reads as junk: nothing tells it from real text.
- The text layer is the PDF's own words, as its maker wrote them: no OCR error, but no order fixed either, so a page of two columns may read across them.
- A PDF of more than 300 pages fails as `too_large`, before any page is read.
