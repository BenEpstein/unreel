# Get a link

A bot hands `unreel '<link>'` a link to a public video on Instagram, X, YouTube or TikTok, a YouTube Short among them, in any form the site writes. unreel fetches it logged out, writes the transcript (the site's captions when they exist in the spoken language, Whisper otherwise) and the screen text, keeps pictures of the screen, deletes the media, and prints one JSON object with `state` `done`.

## Sub-features

- `link-reel` reads an Instagram reel.
- `link-x` reads a video in an X post.
- `link-youtube` reads a YouTube video.
- `link-short` reads a YouTube Short.
- `link-forms` reads every form of one YouTube video (`youtu.be`, a start time, the mobile host, an embed, a link inside a playlist) as the one record of its watch link, with no new fetch.
- `link-tiktok` reads a TikTok video: its words from the video, not from the post's separate sound, and its download with the page cookie, which the job deletes.
- `link-record` leaves `metadata.json`, `transcript.jsonl`, `screen.jsonl` and `pictures/`, with the raw media gone.
- `link-again` answers a second read of a finished link from the record, with no new fetch.

## How to get to it (user POV)

- `unreel '<link>'` with an optional `--lang he|en` and `--wait <seconds>`.
- The same read again polls a running job, reads a failed one again, and returns a finished record.

## Driving it with verify.py

Preconditions:

- A run is open and no Instagram request has been made in it yet.

- **Control reel first.** Run `verify.py control-reel` to get the link, then `verify.py unreel get-link reel -- '<that link>' --wait 300`. Exit 0, `state` `done`, `metadata.extractor` `Instagram`. Run `verify.py check get-link <id> --state done --source-type video`. All `PASS`.
- **X.** Run `verify.py unreel get-link x -- 'https://x.com/nasa_sls/status/1005128647349624832' --wait 600`. Exit 0, `state` `done`, `metadata.extractor` `twitter`. Run `verify.py check get-link <id> --state done --transcript-has 'planetary scientist' --source-type video`. All `PASS`.
- **YouTube.** Run `verify.py unreel get-link youtube -- 'https://www.youtube.com/watch?v=PN-iD6VTmyc' --wait 300`. Exit 0, `state` `done`, `metadata.title` `What's Up: November 2026 Skywatching Tips from NASA`, `metadata.transcript.source` `captions`. Run `verify.py check get-link <id> --state done --transcript-has 'supermoon' --transcript-has 'Southern Taurids' --event captions_choice --pictures 39 --source-type video`. All `PASS`.
- **TikTok.** Run `verify.py unreel get-link tiktok -- 'https://www.tiktok.com/@nasa/video/7679483952507276558?is_from_webapp=1&sender_device=pc' --wait 600`. Exit 0, `state` `done`, `metadata.extractor` `TikTok`, `metadata.webpage_url` `https://www.tiktok.com/@_/video/7679483952507276558`. Run `verify.py check get-link <id> --state done --screen-has 'reading this' --gap 'no speech found' --source-type video`. All `PASS`. Its record log's `media_saved` names `media.mp4`: the words were read from the video, which has music and no speech.
- **Show it.** Run `verify.py unreel get-link show -- show '<id>'`. `pictures` lists 39, each `from` the `to` before it and 0 for the first, and each `<folder>/<file>` exists.
- **Again.** Run `verify.py unreel get-link youtube-again -- 'https://youtu.be/PN-iD6VTmyc' --wait 5`. Exit 0, the same `id` and `state` `done` at once. `verify.py unreel get-link log -- log '<id>'` ends with a `request` event whose `decision` is `already_done`.
- **Forms.** Run `verify.py unreel get-link <label> -- '<link>' --wait 5` for each: `start-time` 'https://youtu.be/PN-iD6VTmyc?t=5', `mobile` 'https://m.youtube.com/watch?v=PN-iD6VTmyc&t=5s', `embed` 'https://www.youtube-nocookie.com/embed/PN-iD6VTmyc', `old-embed` 'https://www.youtube.com/e/PN-iD6VTmyc', `in-playlist` 'https://www.youtube.com/watch?v=PN-iD6VTmyc&list=PLAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'. Each exits 0 with the YouTube step's `id` and `state` `done` at once.
- **Short.** Run `verify.py unreel get-link short -- 'https://www.youtube.com/shorts/FPJU3Ih8_B0' --wait 300`. Exit 0, `state` `done`, `metadata.webpage_url` `https://www.youtube.com/watch?v=FPJU3Ih8_B0`, `metadata.transcript.source` `captions`. Run `verify.py check get-link <id> --state done --transcript-has 'James Webb Space Telescope' --transcript-has 'habitable zone' --source-type video`. All `PASS`.

## Gotchas

- The control reel's content is not known to the map, so its proof is the record, not its words or its count of pictures. A reel with music only has an empty `transcript.jsonl` and the gap `no speech found`, and is still `done`, but its check names no gap, so it fails: set a control reel with speech.
- A reel that fails as `blocked` ends the run: clean up, report it, and wait a day before the next Instagram journey.
- X sometimes tells a logged out reader that a post with a video has none. The X step then fails as `no_video`, or is `done` as a `text post` or `image post`. That is X's answer, not unreel: the check calls it Not proven. Read the post again later.
- `--wait` ends the read, not the job. A read that prints `running` is not a failure: poll with the same read.
- yt-dlp's log, in the record's scratch folder and gone with the job, warns that no JavaScript runtime is found. The video still downloads. A YouTube failure whose `error.detail` names the runtime is a finding.
- The YouTube video is NASA JPL's own, with English captions: if its words change, its captions were redone, not unreel.
- Without its page cookie, TikTok's video download answers `HTTP Error 403: Forbidden`. That failure on the TikTok step is a finding, as is a file in the record or the library that holds a cookie.
- A link is one record by its canonical form, so `youtu.be/<id>` and `watch?v=<id>` give the same `id`. Before the forms were one, `/e/<id>` made a second record with a second fetch.
- The Short is ESA's own, with English captions YouTube made: if its words change, its captions were redone, not unreel.
