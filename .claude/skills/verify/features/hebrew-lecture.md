# Hebrew lecture

A recorded Hebrew lecture on whisper.cpp: `unreel '<audio>' --lang he`. It is cut into chunks, each chunk written as it finishes, so a job that dies carries on from the last finished chunk on the next read.

## Sub-features

- `lecture-hebrew` writes Hebrew text with the Hebrew whisper.cpp model.
- `lecture-resume` says `crashed` on the first read after the worker is killed, then carries on on the next, skipping the chunks already written.
- `lecture-no-picture` gives audio an empty `screen.jsonl` and the reason `no_picture`.
- `lecture-one-lang` refuses a later read that names another language.

## How to get to it (user POV)

- `unreel '<audio>' --lang he --wait 0`, then the same read to poll.

## Driving it with verify.py

Preconditions:

- A run is open, on a tools folder set up with `unreel setup --with-hebrew`.

- **Turn Hebrew on.** Run `verify.py setting with_hebrew true`.
- **Make the audio.** Run `verify.py media he-lecture`. It prints the path of a Hebrew lecture of about 21 minutes, its length and its text.
- **Start it.** Run `verify.py unreel hebrew-lecture start -- '<path>' --lang he --wait 0`. Exit 0, `state` `running`.
- **Wait, then kill.** In one shell loop, run `verify.py unreel hebrew-lecture poll -- '<path>' --wait 2`. The moment `progress` reads `2/<n>`, run `verify.py kill <id>` and leave the loop. It prints the pid it killed. Leave the loop too when `state` is no longer `running`. `progress` `i/n` means chunk `i` of `n` is under way, so `2/<n>` means chunks 0 and 1 are written. A longer `--wait` or a kill by hand misses the last chunk (see Gotchas).
- **Crashed.** The next read finds the running record with no worker and says so, starting nothing. Run `verify.py unreel hebrew-lecture crashed -- '<path>' --wait 0`. Exit 1, `state` `failed`, `error.reason` `crashed`, `attempts` 1.
- **Its log.** Run `verify.py unreel hebrew-lecture crash-log -- log '<id>'`. Exit 0, its events, ending with `request` and `failure` `crashed`. A `worker_log` line with the end of `worker.log` follows only when the worker wrote one: a worker killed by SIGKILL wrote none, so none follows. `tests/test_flag.py` holds the line.
- **Resume.** The read after it is the resume: it reads the failed record again, attempt 2, from the chunks already written. Run `verify.py unreel hebrew-lecture resume -- '<path>' --wait 900`. Exit 0, `state` `done`, `attempts` 2.
- **Check it.** Run `verify.py check hebrew-lecture <id> --state done --transcript-has 'מערך' --transcript-has 'בינארי' --event chunk_skipped --source-type file --gap 'suspect: 0 to 600 s: ' --gap 'suspect: 600 to 1200 s: '`. All `PASS`. In `metadata.json`, `transcript.models` is `["ivrit-ai/whisper-large-v3-turbo-ggml/ggml-model.bin@2130c78"]` and `screen.reason` is `no_picture`.
- **One language.** Run `verify.py unreel hebrew-lecture other-lang -- '<path>' --lang en --wait 5`. Exit 1, stderr `<id> was started with lang he. Delete its folder to redo it with en`.

## Gotchas

- whisper.cpp loads its model once per chunk and peaks at about 2.1 GB.
- If the job is `done` before the kill, `lecture-resume` is not proved. Report it so. The file's id is the hash of its bytes, so a second try needs a new run: `cleanup`, `init`, `media he-lecture`.
- The audio is about 1,278 s: about 39 s of speech at the start of each of the first 2 chunks of 600 s, silence after it, and a last chunk of that speech twice, so the kill has time to land while it is read. A tail under 30 s would join the chunk before, so `verify.py media` fails when the speech gets too short for 3 chunks.
- Chunks are fixed at 600 s. The speech detector skips the silence, so each chunk costs Whisper about the time of its speech.
- After the kill, whisper-cli may still run and hold the turn. The resumed worker stops it, a `guard` event with `rule` `orphan_killed`, before its turn starts. `check --event` matches names only, so look for that `rule` in the copied `log.jsonl`. That is unreel's own crash path.
- Kill with `verify.py kill`, which confirms the pid is this record's worker. Never kill by process name.
- This journey's chunks are mostly silence, so its first two chunks each have a `few_words` suspect mark, which its check names with `--gap`. A line that runs into the silence may have a `stretched` one: expected, but no `--gap` names it, so the check fails on it: report it with the line.
- A record keeps its first language. A later read that names a different one is refused.
