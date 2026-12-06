# Get an image

A bot hands `unreel '<link>'` a link straight to a JPEG, PNG or WebP file, or `unreel '<file>'` the path of one on this machine. unreel tells it is an image by its first bytes, reads its text with the OCR as a post of one item, keeps it as one picture, and prints `state` `done`: `metadata.source_type` `image` for a link, `file` for a file, an empty transcript with the gap `no audio track: an image`, and one screen line and one picture with `item` 1.

## Sub-features

- `image-link` reads a direct link to an image: one download, no transcript.
- `image-file` reads an image file and leaves it where it was.
- `image-show` lists the picture with `item` 1 and `file`, no `from` or `to`.

## How to get to it (user POV)

- `unreel '<link or file>'`, then `unreel show '<id>'`.

## Driving it with verify.py

Preconditions:

- A run is open. Neither step asks Instagram anything.

- **Image link.** Run `verify.py unreel get-image link -- 'https://assets.science.nasa.gov/content/dam/science/cds/svs/a010000/a014900/a014974/NASA_Pandora_SmallSat_Infographic.png' --wait 180`. Exit 0, `state` `done`, no `metadata.duration`. Run `verify.py check get-image <id> --state done --source-type image --screen-has 'apple-vision:disentangle the signals' --screen-has 'James Webb' --pictures 1 --gap 'an image'`. All `PASS`.
- **Image file.** Run `verify.py media en-video`. Beside the video it prints, in the same folder, is `en-video.png`, the card of known text the video shows. Run `verify.py unreel get-image file -- '<that folder>/en-video.png' --wait 120`. Exit 0, `state` `done`. Run `verify.py check get-image <id> --state done --source-type file --screen-has 'elephants' --screen-has '4729' --pictures 1 --gap 'an image'`. All `PASS`, and `en-video.png` is still where it was.
- **Show it.** Run `verify.py unreel get-image show -- show '<the link id>'`. `transcript` is `[]`. `screen_text` holds one line with `item` 1. `pictures` lists `item` 1, with no `from` or `to`, its `<folder>/<file>` 720 px on its longer side: 512 by 720 for this portrait infographic.

## Gotchas

- Only a link yt-dlp's generic reader takes as a direct link is downloaded to tell: a site's own reader, such as YouTube's, never gives an image.
- The link's name and the server's word do not count, only the file's first bytes: a GIF, a HEIC or a page is no image, whatever its link ends with.
