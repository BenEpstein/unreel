# Stop, and one job at a time

One job runs on the Mac at a time: a second read waits for the turn, `status` lists it under `waiting`, and it runs once the first ends. `unreel stop` ends this library's running and waiting jobs and waits until they end: each ends `failed` with reason `stopped`, `stop` prints them under `ended`, and the next read of the same link or file reads it again, one attempt more. The MCP tool `stop` does the same.

## Sub-features

- `stop-queue`: a second read waits behind the running job, and `status` names the running job and the waiting one.
- `stop-cli`: `stop` ends the running and the waiting job, prints them under `ended` with `worker` `idle`, and each record says `failed`, `stopped`.
- `stop-again`: the next read of a stopped record runs it again, its `attempts` one more.
- `stop-mcp`: the MCP tool `stop` ends a running job the same way.
- `stop-one-at-a-time`: two reads started together both end `done`, the second getting its turn only after the first wrote its record.

## How to get to it (user POV)

- `unreel '<link or file>' --wait 0` starts a read and answers at once; a second one waits.
- `unreel status`, `unreel stop`
- An agent calls the MCP tools `read` with `wait` 0, `status` and `stop`.

## Driving it with verify.py

Preconditions: a run is open in which neither `he-lecture` nor `en-video` was read yet, on a tools folder set up with `unreel setup --with-hebrew`. It loads the Hebrew Whisper model three times, two of them for a second or so, and reads `en-video` once: about a minute of Mac time. No network.

- **Make the files.** Run `verify.py setting with_hebrew true`, `verify.py media he-lecture` and `verify.py media en-video`.
- **Start one, queue one.** Run `verify.py unreel stop lecture -- '<he-lecture>' --lang he --wait 0`. Exit 0, `state` `running`; call its id `<he>`. At once run `verify.py unreel stop waiting -- '<en-video>' --lang en --wait 0`. Exit 0, `state` `running`; call its id `<en>`.
- **Status.** Run `verify.py unreel stop status-both -- status`. `worker` `running`, `job.id` `<he>` and `job.library` the scratch library, and `waiting` one entry, `id` `<en>`, the scratch library and this checkout.
- **Stop.** Run `verify.py unreel stop stop -- stop`. Exit 0 within seconds, one JSON object: `ended` holds `{"kind": "job", ..., "id": "<he>"}` and `{"kind": "waiting", ..., "id": "<en>"}`, then `worker` `idle`, `job` null and `waiting` `[]`.
- **Both stopped.** Run `verify.py unreel stop show-lecture -- show '<he>'` and `verify.py unreel stop show-waiting -- show '<en>'`. Each exits 0 with `state` `failed`, `error` `{"reason": "stopped", "detail": "`unreel stop` ended it"}` and `attempts` 1. `pgrep -fl '_work <he>'`, `pgrep -fl '_work <en>'` and `pgrep -fl 'whisper-cli|llama-server'` print nothing, unless a live job took the turn once `stop` freed it: `status` names that one.
- **Again, then stop through MCP.** Run `verify.py unreel stop lecture-again -- '<he-lecture>' --wait 0`. Exit 0, `state` `running`, `attempts` 2. Run `verify.py mcp stop mcp-stop -- stop '{}'`. Exit 0, `ended` holds the job `<he>` alone, `worker` `idle`. Run `verify.py unreel stop show-again -- show '<he>'`: `failed`, `stopped`, `attempts` 2.
- **One at a time.** Run `verify.py unreel stop lecture-3 -- '<he-lecture>' --wait 0` (`attempts` 3) and at once `verify.py unreel stop waiting-2 -- '<en-video>' --wait 0` (`attempts` 2). Run `verify.py unreel stop status-queue -- status`: `job.id` `<he>`, `waiting` `<en>`. Run `verify.py unreel stop waiting-done -- '<en-video>' --wait 600`: exit 0, `state` `done`. Run `verify.py unreel stop lecture-done -- '<he-lecture>' --wait 900`: exit 0, `state` `done` at once. Run `verify.py check stop <he> --state done --transcript-has 'מערך' --source-type file --gap 'suspect: 0 to 600 s: ' --gap 'suspect: 600 to 1200 s: '`. All `PASS`. In the scratch library, `<he>/log.jsonl`'s last `record_written` comes before `<en>/log.jsonl`'s last `worker_turn`.

## Gotchas

- A stopped job keeps its `.scratch/<id>` folder, as every failure that is not the source's fault does, so the next read reuses it; that read removes it once the record is written.
- `stop` ends only the library of the settings it runs on: another library's job runs on. The live library never has a job in a run, so that part is held by `tests/test_one_job.py`, not here.
- The made lecture is 21 minutes of mostly silence, so the Hebrew model is still loading or on its first chunk when `stop` comes: the steps after `--wait 0` run at once, with nothing between them.
