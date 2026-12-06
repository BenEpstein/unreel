# Links and files that cannot be read

A link or file unreel cannot read ends as `failed` with a failure reason and exit code 1. unreel never retries by itself: the same read again reads it again, and fails again the same way. A dead Instagram reel is told from a block by the control reel: when the control reel still loads, the reel is dead.

## Sub-features

- `fail-dead` gives a link to no video the failure reason `dead`.
- `fail-dead-reel` checks the control reel and gives a dead reel `dead`, with a `control_reel` event.
- `fail-unsupported` gives a site yt-dlp cannot read `unsupported`.
- `fail-kind` gives a file of a kind unreel does not read `unsupported`, naming its kind, before any model runs.
- `fail-private` gives a link to this Mac or a network it is on `private_address`, before any connection.
- `fail-many` refuses a YouTube link of no one video, such as a playlist, before any request, with no record.
- `fail-youtube-post` refuses a YouTube post, which yt-dlp has no reader for, with no record.
- `fail-again` reads a failed link again on the same read, and fails it again, one attempt more.

## How to get to it (user POV)

- `unreel '<link>'` or `unreel '<file>'`, then `unreel list --state failed` for every failure and why.

## Driving it with verify.py

Preconditions:

- A run is open. For the dead reel only: the control reel journey of [get-link](./get-link.md) ran first and loaded, so 2 Instagram page requests are left. The other steps need no Instagram.

- **Dead YouTube link.** Run `verify.py unreel get-failure dead -- 'https://www.youtube.com/watch?v=aaaaaaaaaaa' --wait 120`. Exit 1, `state` `failed`. Run `verify.py check get-failure <id> --state failed --reason dead`.
- **Dead reel.** Run `verify.py unreel get-failure dead-reel -- 'https://www.instagram.com/reel/AAAAAAAAAAA/' --wait 120`. Exit 1, `state` `failed`. Run `verify.py check get-failure <id> --state failed --reason dead --event control_reel`.
- **Unsupported site.** Run `verify.py unreel get-failure unsupported -- 'https://example.com/' --wait 120`. Exit 1. Run `verify.py check get-failure <id> --state failed --reason unsupported`.
- **A file of another kind.** Run `verify.py media en-video`. Beside the video it prints is `en-video.png`, its card. Make a GIF of it: `/usr/bin/sips -s format gif '<that folder>/en-video.png' --out '<that folder>/en-video.gif'`. Run `verify.py unreel get-failure kind -- '<that folder>/en-video.gif' --wait 120`. Exit 1, `state` `failed`, `error.detail` `en-video.gif is gif, and unreel reads only mov,matroska,ogg,mp3,wav,aiff,flac,aac,mpegts`. Run `verify.py check get-failure <id> --state failed --reason unsupported`.
- **A playlist.** Run `verify.py unreel get-failure playlist -- 'https://www.youtube.com/playlist?list=PLAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' --wait 5`. Exit 1, no JSON, and the text `refused https://www.youtube.com/playlist?list=PLAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA: the YouTube link names no one video`, ending `Send each video's own link`.
- **A YouTube post.** Run `verify.py unreel get-failure youtube-post -- 'https://www.youtube.com/post/UgkxAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA' --wait 5`. Exit 1, no JSON, and the text `unreel cannot read a YouTube post`.
- **Again.** Run `verify.py unreel get-failure again -- 'https://example.com/' --wait 120`. Exit 1, the same `error`, `attempts` 2. Run `verify.py unreel get-failure again-log -- log '<id>'`: its last `request` has `decision` `retry`, and a `failure` follows it.
- **Listed.** Run `verify.py unreel get-failure list -- list --state failed`. One line per failed record above, 4 in all (the one read again is the `example.com` record), each with its reason in `error.reason`.
- **A link to this Mac.** After [read-library](./read-library.md), whose counts leave its record out: run `verify.py unreel get-failure private -- 'http://127.0.0.1/' --wait 120`. Exit 1, `error.detail` `unreel refuses 127.0.0.1: that is an address of this Mac or a network it is on, and a link reaches public addresses only`. Run `verify.py check get-failure <id> --state failed --reason private_address`.

## Gotchas

- A dead link that comes back as `fetch_error` is a finding, not a pass. The exception is YouTube throttling: see the driving conventions in [README](./README.md).
- A reel Instagram sends to the login page while the control reel still loads ends as `restricted`, not `dead`. That is unreel's rule for a reel that asks for a login, not an unreel bug: report the dead-reel step as skipped, reason `restricted`.
- The dead reel costs 2 Instagram page requests: the reel and the control reel. If the control reel fails too, the reason is `blocked`: stop the run.
- A still PNG, JPEG or WebP file is not a file of another kind: it is read as an image ([get-image](./get-image.md)).
- A read whose arguments unreel refuses (a path that is not a file) exits 1 with no record, and logs a `request` with `decision` `refused` and no id in the library log. That is a refusal, not a failure. A file of a kind unreel does not read is a failure: it gets a record.
