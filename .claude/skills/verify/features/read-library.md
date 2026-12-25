# Read the library

A bot finds what unreel already holds without starting a job: `list` gives one line per record, `show` one record as one JSON, `log` every event of one record, `status` and `stats` the counts, and `flag` notes that a record is wrong at a time. None of them runs a model, fetches or waits for the turn.

## Sub-features

- `read-list` prints one line per record, `--state` keeps one state, `--suspect` only the records a rule marked, and `--last` the records that changed last, newest first.
- `read-show` prints one record, found by its id or its link, with its transcript and screen text, and refuses an id the library does not hold.
- `read-log` prints one record's events, found by its id or its link, and refuses an id the library does not hold.
- `read-flag` adds a flag to `flags.jsonl` and to the record log of a record found by its id or its link, and `flag --list` prints it.
- `read-status` counts records by state, failures by reason and flags.
- `read-stats` counts finished and failed jobs from the library log, and `--by` sets the period of `trend`.

## How to get to it (user POV)

- `unreel list [--state done|running|failed|forgotten] [--suspect] [--last N]`
- `unreel show '<id or link>' [--wait S]`
- `unreel log '<id or link>'`
- `unreel flag '<id or link>' [--at <time>] --note '<what is wrong>'` and `unreel flag --list`
- `unreel status`
- `unreel stats [--since 1d] [--by day|week]`

## Driving it with verify.py

Preconditions:

- A run is open in which [get-link](./get-link.md) and [get-file](./get-file.md) ran in full, [get-failure](./get-failure.md) up to its list, and no other journey yet. The counts below are of their 10 records and 12 jobs: get-file's `--reread-screen` and get-failure's read again are jobs of their own. Call the `en-video` record's id `<en>`. This file only reads: it needs no model and no network.

- **List.** Run `verify.py unreel read-library list -- list`. 10 lines, one per record. Run `verify.py unreel read-library list-done -- list --state done`: 6 lines, all `done`, one with `id` `<en>`, `title` `en-video` and `source` the media path as resolved (`/private/var/...` where `media` printed `/var/...`).
- **Show.** Run `verify.py unreel read-library show -- show '<en>'`. Exit 0, one JSON object with `id` `<en>`, `state` `done`, `metadata.title` `en-video`, `source.kind` `file`, `lang` null, `suspect` empty, `transcript` a list of lines holding `orange kettle`, `ocr` `apple-vision`, `screen_text` a list of lines with no `ocr` of their own, and `pictures` empty: get-file's reread removed them.
- **Show by link.** Run `verify.py unreel read-library show-link -- show 'https://youtu.be/PN-iD6VTmyc'`. Exit 0, the YouTube record: `state` `done`, `metadata.title` `What's Up: November 2026 Skywatching Tips from NASA`.
- **Show a failure.** Run `verify.py unreel read-library show-failed -- show 'https://www.youtube.com/watch?v=aaaaaaaaaaa'`. Exit 0: only a read exits 1 on a failure. `state` `failed`, `error.reason` `dead`, `metadata` empty, `transcript` and `screen_text` null, `pictures` empty.
- **Show an unknown id.** Run `verify.py unreel read-library show-unknown -- show 'aaaaaaaaaaaaaaaa'`. Exit 1, stderr `no record aaaaaaaaaaaaaaaa in <scratch library>`.
- **Log.** Run `verify.py unreel read-library log -- log '<en>'`. Exit 0, one JSON object per line, every `id` `<en>`, holding `request`, `worker_start` and `record_written`. Run `verify.py unreel read-library log-link -- log 'https://youtu.be/PN-iD6VTmyc'`. Exit 0, every `id` the YouTube record's. Run `verify.py unreel read-library log-unknown -- log 'aaaaaaaaaaaaaaaa'`. Exit 1, stderr `no log for aaaaaaaaaaaaaaaa in <scratch library>`.
- **Flag.** Run `verify.py unreel read-library flag -- flag '<en>' --at '0:03' --note 'verify: test flag'`. Exit 0, one line `{"flagged": "<en>", "at": 3.0, "note": "verify: test flag"}`. Run `verify.py unreel read-library flag-list -- flag --list`: one line, `id` `<en>`, `event` `flag`, the same `at` and `note`. Run `verify.py unreel read-library flag-log -- log '<en>'`: its last line is that `flag` event.
- **Flag an unknown id.** Run `verify.py unreel read-library flag-unknown -- flag 'aaaaaaaaaaaaaaaa' --note 'x'`. Exit 1, stderr `no record aaaaaaaaaaaaaaaa in <scratch library>`. Run `verify.py unreel read-library flag-list-after -- flag --list`: still one line.
- **Status.** Run `verify.py unreel read-library status -- status`. Exit 0, one JSON object. `records` is `{"done": 6, "failed": 4}`, `failures` is `{"dead": 2, "unsupported": 2}`, `flags` 1.
- **Stats.** Run `verify.py unreel read-library stats -- stats --since 1d`. Exit 0, one JSON object. `log.file` is the scratch library's `library.jsonl`. `now.done` 7 and `now.failed` 5, `now.failed_by_reason.total` 5, `attention` empty and `schema` 4.
- **Suspect and last.** Run `verify.py unreel read-library list-suspect -- list --suspect`. Exit 0, no line: `status` counted `suspect` 0. Run `verify.py unreel read-library list-last -- list --last 2`. Exit 0, 2 lines, newest first: the `example.com` record read again, then the GIF's. A flag changes no record.
- **Trend.** Run `verify.py unreel read-library stats-by -- stats --since 1d --by day`. Exit 0, `trend.by` `day`, one period, today's date, with `jobs` 12. Run `verify.py unreel read-library stats-week -- stats`: `trend.by` `week`, one period named like `2026-W49`, `jobs` 12.

## Gotchas

- `status` reports the whole machine's turn: `worker` is `running` and `job` names another `library` while any job on the Mac holds the turn, `waiting` lists the jobs of every library that wait for it, and `runs` the benchmark runs. That is not a scratch job. `records`, `suspect`, `failures` and `flags` are this library's.
- `stats` counts jobs that ended, not records: a read answered from the record (`already_done`) adds no job.
- `attention` leaves out reasons that are the link's own, such as `dead`, `no_video` and `unsupported`, so a line there after these journeys is a finding. Run after a Hebrew lecture, it also holds the killed worker and its `orphan_killed` guard: that is why this file runs before them. A `live_first` guard there means a real save went ahead of a scratch job: that is unreel's rule, not a finding.
- `show`, `log` and `flag` take a link or an id, never a path: a media file's record is found by the `id` its read printed, and an id with a `/` or that starts with `.` is refused.
