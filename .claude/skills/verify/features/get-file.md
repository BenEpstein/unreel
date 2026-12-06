# Get a media file

A bot hands `unreel '<file>'` the path of a video on this machine. unreel writes its transcript with Whisper and reads its screen text, keeps the file itself, and prints `state` `done`.

## Sub-features

- `file-words` writes the spoken words to `transcript.jsonl`.
- `file-screen` writes the screen text to `screen.jsonl`, read by Apple Vision alone for a record with no Hebrew speech and no Hebrew on screen.
- `file-kept` leaves the user's file where it was and deletes only the record's scratch folder, `.scratch/<id>`.
- `file-pictures` keeps pictures of the screen in `pictures/`, at most 720 px, and `show` lists each with its `from`, `to` and `file`. `keep_pictures = false` keeps none and still reads the screen.

## How to get to it (user POV)

- `unreel '<path>'` with an optional `--lang he|en` and `--wait <seconds>`.
- `unreel '<path>' --reread-screen` reads the screen of a `done` record again, and gives it the pictures the settings ask for.

## Driving it with verify.py

Preconditions:

- A run is open.

- **Make the file.** Run `verify.py media en-video`. It prints the path of a short English video with known speech and a card of known text.
- **Get it.** Run `verify.py unreel get-file en -- '<path>' --wait 300`. Exit 0, `state` `done`, `metadata.title` `en-video`.
- **Check it.** Run `verify.py check get-file <id> --state done --transcript-has 'kettle' --transcript-has 'apples' --screen-has 'apple-vision:elephants' --screen-has '4729' --ocr 'apple-vision' --pictures 4 --source-type file`. All `PASS`, the media file among them. 4 follows from the picture rule in `src/unreel/model/screen.py`: the video is one still card, so one picture by its words, and a video with under 8 of those is topped up to 8 with frames spread in time, so every frame when it has 8 or fewer. This video gives 4 frames, at 0, 2, 4 and 6 s: `screen.frames_sampled` in the copied `metadata.json`. If that count is another, the picture count follows it and the map's 4 is the finding.
- **Show it.** Run `verify.py unreel get-file show -- show <id>`. `pictures` lists 4, with `from` 0, 0, 2 and 4 and `to` 0, 2, 4 and 6, and each `<folder>/<file>` exists.
- **Turn it off.** Run `verify.py setting keep_pictures false`, then `verify.py unreel get-file reread-off -- '<path>' --reread-screen --wait 300`. Exit 0, `state` `done`, the same `id`. Run `verify.py check get-file <id> --state done --screen-has '4729' --pictures 0`. All `PASS`: the reread removed the 4.
- **Turn it on again.** Run `verify.py setting keep_pictures true`, so the later journeys keep pictures.

## Gotchas

- The id of a file is the hash of its bytes, so `media` made again gives a new id only when `say`, the card or ffmpeg make other bytes. A second read of the same bytes prints the same record, and its `request` in the record log has `decision` `already_done`.
- `metadata.path` and the record's `source` are the path as resolved: `/private/var/...` where `media` printed `/var/...`.
- The speech is a synthetic voice. Whisper hears it well, but a check on a single short word is fragile: check content words.
- `metadata.json` for a file holds `title`, `path`, `bytes`, `source_type` `file`, `duration`, `transcript` and `screen`, and no site metadata.
