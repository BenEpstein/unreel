# Setup

`unreel setup` downloads ffmpeg, ffprobe, whisper-cli and the Vision OCR tool from the tools release, and llama-server when a Surya model is in use, for Hebrew or the one `screen_model` names, fetches the models into the tools folder, then applies the transcript rules to every finished record again and prints `{"recheck": ...}`. `--with-hebrew` adds the Hebrew speech model and the Hebrew OCR and saves `with_hebrew = true`. It takes the turn, so it is refused while a job runs, waits or a benchmark run holds the Mac, and it is safe to run twice. `--tailscale`, `--funnel` and their `--no-` forms are [door](./door.md)'s and [funnel](./funnel.md)'s.

## Sub-features

- `setup-ready`: on a set up Mac, `status` shows `missing` `[]` and `hebrew` `on`, and every tool a read needs runs.
- `setup-fresh`: on a fresh Mac, the installer and `setup` build and fetch everything, and an English and a Hebrew video are read. `fresh_mac.py`.
- `setup-again`: a second `setup` prints `ready.` and a `recheck` with the same counts, and changes no record.
- `setup-refused`: `setup` is refused while a job runs or waits.

## How to get to it (user POV)

- [docs/setup/mac.md](../../../../docs/setup/mac.md): the installer, then `unreel setup [--with-hebrew]`.
- `unreel status` names each missing file and the command that installs it.

## Driving it with verify.py

Preconditions: none for the first step. A plain `setup` never runs from a run: it would only find the linked tools already there. A model switch does, in [switch-model](./switch-model.md).

- **Ready.** Run `.venv/bin/unreel status`, on the live settings. `missing` is `[]`, `hebrew` is `on`, and `version` is this checkout's commit. Every other journey of a run is the proof that the tools work: `doctor` refuses a run on a Mac that is not set up.
- **A fresh Mac.** Only when the maintainer asks, with nothing else on the Mac: `fresh_mac.py`, as SKILL.md says. Its `--setup-ref` must hold `origin/main`.
- **The door on and off.** The owner's step, with them at the Mac: `unreel setup --tailscale` prints the door's address, `status` shows `door.route` `ours` and `launch_agent` `loaded`, and an agent on another device reads through it; `unreel setup --no-tailscale` prints `door: off`, and `status` shows `door` `off`.
- **Again, and refused.** The owner's step, with nothing running: `unreel setup` twice. Each prints `ready. tools: <tools>  library: <library>  command: <command>` and one `{"recheck": {...}}` line, the second with the same `checked` and no `repaired`. With the Funnel node on, setup also rebuilds and restarts it, and prints `funnel: on, letting in ...` last. Then start a long read with `--wait 0` and run `unreel setup` beside it: exit 1, `setup refused` naming the job, and the read ends `done`.

## Gotchas

- `setup` of a run writes only the run's scratch tools folder, and leaves the Funnel node of the live one alone. `--tailscale`, `--funnel` and their `--no-` forms act on the user's own launchd services whatever the settings say, so the helper refuses them.
- `tests/test_setup.py` covers the refusals and the recheck with fakes.
- No step here is a `verify.py` step, so `cleanup`'s table lists this journey as not run: report its steps by hand.
