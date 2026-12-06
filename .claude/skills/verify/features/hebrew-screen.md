# Hebrew screen text

A video whose speech is Hebrew has its screen read by two OCRs: Surya 2.5 for the Hebrew, and Apple Vision for the English Surya leaves out. `metadata.json` names both as `surya-2.5+apple-vision`, and `screen.jsonl` holds the Hebrew lines and keeps the English ones. Hebrew needs `with_hebrew = true`, which `unreel setup --with-hebrew` saves. With Hebrew off, a Hebrew record is not read: a reread keeps the screen it had, with a gap that names the setup to run.

## Sub-features

- `he-screen-surya` writes Hebrew lines with the OCR `surya-2.5`.
- `he-screen-english` keeps the English line on the same frame.
- `he-screen-words` writes the Hebrew speech.
- `he-screen-pictures` keeps the card's frames as pictures, read by both OCRs or by Vision alone: one slide is under 8 pictures, so it is topped up to 8 with frames spread in time.
- `he-screen-reread-fails` keeps the record's screen text and pictures when a reread's Surya fails, with the gap `screen not read again,` and the event `reread_failed`.
- `he-screen-off` keeps a Hebrew record's screen text and pictures when Hebrew is off and its screen is read again, with the gap ``screen not read again, not_set_up: the speech is Hebrew and Hebrew is off: run `<command> setup --with-hebrew`, then read it again``, `<command>` the path of the `unreel` that ran.

## How to get to it (user POV)

- `unreel '<path or link>' --lang he`.
- `unreel setup --with-hebrew` once, which saves `with_hebrew = true` in `~/.config/unreel/settings.toml`.
- `unreel settings set with_hebrew false`, then `unreel '<path>' --reread-screen` for a record read before.

## Driving it with verify.py

Preconditions:

- A run is open, on a tools folder set up with `unreel setup --with-hebrew`. `keep_pictures` is not false: [get-file](./get-file.md) turns it on again.
- This journey runs last: its last steps make Surya fail, then turn Hebrew off, for the rest of the run.

- **Turn Hebrew on.** Run `verify.py setting with_hebrew true`. It prints `"new": true`. `doctor` checked the Hebrew files only if the live settings have it on already: a missing one fails the get as `not_set_up`, which means the tools folder was not set up with `--with-hebrew`.
- **Make the video.** Run `verify.py media he-video`. It prints the path of a short video with Hebrew speech and a card with a Hebrew line and an English line.
- **Get it.** Run `verify.py unreel hebrew-screen get -- '<path>' --lang he --wait 600`. Exit 0, `state` `done`, no gap that starts with `screen not read`.
- **Check it.** Run `verify.py check hebrew-screen <id> --state done --transcript-has 'בוקר' --screen-has 'surya-2.5:שלום עולם' --screen-has 'quarterly report' --ocr 'surya-2.5+apple-vision' --pictures 3 --source-type file`. All `PASS`. The card is one slide and the video gives 3 frames, at 0, 2 and 4 s (`screen.frames_sampled` in the copied `metadata.json`, though `media` prints 6.5 s), so it keeps all 3. If that count is another, the picture count follows it and the map's 3 is the finding.
- **Make Surya fail.** Run `verify.py setting screen_model_memory_limit_mb 200`. Surya and its `llama-server` pass 500 MB while the model loads, so the guard stops it as `memory`: its detail names the tool `python`, the whole group counted.
- **Read the screen again, and fail.** Run `verify.py unreel hebrew-screen reread-fails -- '<path>' --reread-screen --wait 300`. Exit 0, `state` `done`, the same `id`. Run `verify.py check hebrew-screen <id> --state done --screen-has 'surya-2.5:שלום עולם' --ocr 'surya-2.5+apple-vision' --gap 'screen not read again, memory:' --event reread_failed --pictures 3`. All `PASS`: the screen text and the 3 pictures of the first read are still there.
- **Turn Hebrew off.** Run `verify.py setting with_hebrew false`. It prints `"new": false`.
- **Read the screen again.** Run `verify.py unreel hebrew-screen reread-off -- '<path>' --reread-screen --wait 300`. Exit 0, `state` `done`, the same `id`. Run `verify.py check hebrew-screen <id> --state done --transcript-has 'בוקר' --screen-has 'surya-2.5:שלום עולם' --ocr 'surya-2.5+apple-vision' --gap 'screen not read again, not_set_up: the speech is Hebrew and Hebrew is off' --gap 'screen not read again, memory:' --event reread_failed --pictures 3`. All `PASS`: the record still has the first read's screen.

## Gotchas

- The OCR is chosen by the frames, the speech and the metadata: Hebrew speech or `--lang he` sends the video to Surya without a first Vision read, and the event `ocr_picked` names why. Hebrew text on a video with English speech goes to Surya only when Vision leaves the marks of unread Hebrew on 2 or more frames and 1 in 20 of them, or the title or description has Hebrew letters. Hebrew that leaves no mark stays unread: that is documented, not a finding.
- The English line may come from either OCR: Vision's line is kept only at confidence 1.0 and when at most half of it lies under any one block Surya wrote text for. So the English check names no OCR.
- `--reread-screen` keeps the transcript and the record's language, so the speech still counts as Hebrew. The id of a file is the hash of its bytes, so a plain second read would answer from the record.
- Surya starts its own `llama-server`, which reads its 1.1 GB model into memory and reads `screen_model_frames_at_once` frames at once, with its prompt cache off. Surya, `llama-server` included, peaks near 2.4 GB on this video, under `screen_model_memory_limit_mb`. `metadata.json` `screen.peak_footprint_mb` is the larger peak of Vision and Surya.
- A Surya failure (`ocr_error`, `memory` or `tool_timeout`) writes the record with an empty `screen.jsonl`, `screen.reason` `ocr_failed` and a gap naming Surya: for this journey that is a finding. A Surya file missing from the tools folder fails the whole job as `not_set_up`.
- `setup` without `--with-hebrew` and with Hebrew off skips the Hebrew speech model, the Surya files and llama.cpp. A run never runs `setup`, so that is not driven here.
