---
name: verify
description: Prove unreel works on the real machine. Drives the real `unreel` command line the way a bot does (full path, quoted args, JSON read back) with real models and the real network, in a scratch library, and keeps the proof. Use before saying an unreel change works, after a setup or tool change, or to check a journey from the feature map.
metadata:
  internal: true
---

# Verify unreel

unreel is a command line program. There is no server: every journey is one `unreel` command, or a few, against a scratch library, and its proof is the JSON it prints, its exit code, the record's files and its record log.

This skill does real runs by hand. The check (`hooks/check.py prove`) runs the real runs a PR's files owe, and `check.py main` the model run or one English reel. By hand, run only what the change touches or what is new: about a minute of Mac time.

Everything goes through the helper, run with this checkout's own Python:

```text
.venv/bin/python .claude/skills/verify/verify.py <command>
```

Below, `verify.py` means that line. Run it from the checkout root. It reads the live settings, `~/.config/unreel/settings.toml`, or the file `UNREEL_SETTINGS` names. In zsh a variable holding the line does not split into words, so write it in full or define `v() { .venv/bin/python .claude/skills/verify/verify.py "$@"; }` in the same shell call. `verify.py --help` lists every command.

## The machine is shared

The turn, the Instagram stamp and the live tools folder's builds and default models are shared with every other library and checkout on the machine, and the helper and unreel hold their rules. Two are yours:

- Start only when `doctor` passes, so the run does not hold up real work.
- Once an Instagram read fails as `blocked`, the helper refuses Instagram for the rest of the run: stop the run, `cleanup` and report it.

## 1. Launch

There is nothing to keep alive. Bring the checkout up to date and build its environment, which also makes `.venv/bin/unreel`, the command under test:

```text
git fetch origin && uv sync --locked
```

The code under test is this checkout, as it is on disk. `doctor` reports its version and `code_matches_origin_main`. Edit nothing in a checkout that other callers run.

## 2. Doctor

```text
verify.py doctor
```

Read only. It prints one JSON object and exits 1 with `problems` when the machine is unfit. Run it first, and again whenever anything looks off.

A busy machine is the common case. Wait with `verify.py wait --minutes <n>`: it returns with `doctor`'s report once the machine is free, and at its end it fails, naming what is still in the way. Report that and stop. Write no wait loop of your own. `.venv/bin/unreel status`, on the live settings, is the one `unreel` command run outside the helper: it changes nothing.

A missing tool means the machine is not set up: stop and report it. Setting up is the machine owner's step, never part of a run.

### Trying a model outside unreel

A model test that is not a `unreel` command, such as a scratch script trying a new OCR setting, runs only through

```text
verify.py guarded --ceiling-mb <n> -- <command>
```

It does not wait, so run `wait` first.

## 3. Open a run

```text
verify.py init
```

It runs `doctor` and refuses on any problem. Then it makes a scratch library with its own `settings.toml` and the proof folder `~/.cache/unreel/verify/<date>/<time>/` (`proof` in its JSON), and prints both. One run is open per checkout until `cleanup`: never clean up a run you did not open.

The scratch settings are the live settings with `library` set to the scratch library and `tools` to a scratch tools folder, whose tools and default models are links to the live ones, file by file: a `setup` of a run, as [switch-model](features/switch-model.md) runs, writes only there. Chunks are fixed at 600 s, so the made lecture lasts about 21 minutes: its speech starts each of 3 chunks and silence fills the rest, which Whisper skips. The Hebrew journeys need a tools folder set up with `unreel setup --with-hebrew`, and start with `verify.py setting with_hebrew true`.

One journey needs a setting the live library does not have: `verify.py setting <name> <value>` saves it in the scratch settings through `unreel settings set`, for the rest of the run. It takes only the names a feature file needs, and a memory limit only goes down, so a run never loosens the machine's guards.

## 4. Drive

Read [features/README.md](features/README.md), then the feature file of each journey you run. Each file gives the exact calls and the checks.

Every `unreel` command goes through the helper, which runs `.venv/bin/unreel` by its full path on the scratch settings:

```text
verify.py unreel <journey> <label> -- 'https://www.youtube.com/watch?v=PN-iD6VTmyc' --wait 300
```

Write every link and path in single quotes, as a bot does. The helper prints the exit code and the output, and keeps the step in `<proof>/<journey>/<nn>-<label>.json`. The `id` in the printed JSON names the record.

Then check the record:

```text
verify.py check <journey> <id> --state done [--transcript-has <words>] [--screen-has [<ocr>:]<words>] [--gap <words>] ...
```

`verify.py check --help` lists the checks. It copies the record's files into the proof and prints one `PASS` or `FAIL` line per check, and exits 1 on any `FAIL`. A gap that no `--gap` names fails. It always checks that the live library log gained no line for this id since `init`. A check is named by the journey's last step that printed the id, so a check after each of two steps keeps both; a check with no such step is refused.

Media for the file journeys is made on the spot from text the helper holds, so the expected words come from outside unreel:

```text
verify.py media en-video | he-video | he-lecture
```

It prints the file's path, its length and its spoken and screen text. The file lives in the run's temporary folder and goes with it. It encodes with the full ffmpeg on PATH, such as Homebrew's: unreel's own only reads.

## 5. Proof

A journey passes only on its own proof: the command, its JSON, its exit code, the record's files and its events. The proof is the real path a bot takes: `unreel '<link>'` on a real link or file, with the real models. Never a test helper, never an internal function, never a fake.

A journey that fails is a finding. Never change a check, a link or a setting to make it pass. Record what was expected and what came, and when it is a bug in unreel, file an issue. A journey you skipped is reported as skipped, with why, never as verified by another one.

One case is a limit of the model, not a bug: Whisper or an OCR gets one check word wrong while the rest of the text is right. Report the check as failed, with the word it heard. Changing that word in the feature file is a fix to the map for a later PR, with the misheard word in its Gotchas, as `get-link.md` has for "long trunks".

The proof holds transcripts and screen text of other people's public posts. It stays in `~/.cache/unreel/verify/` and never enters git.

## 6. Cleanup

```text
verify.py cleanup
```

It ends only the scratch library's jobs, deletes the run's temporary folder with its media, keeps the proof folder and closes the run. Last, it prints a table of every step with the commit it ran on, its command, exit code, time and checks, then each journey of the feature map that did not run. Paste that table into the PR: the proof folder stays on this Mac, so the PR names no local path. The check's PR comment notes any PR that does.

Run `cleanup` after every run, a failed one too, before a new `init`.

## 7. Report

Per journey: ran, passed, failed or skipped, with the `unreel` version from `doctor.json`, and for each failure the check that failed and what was seen.

`fresh_mac.py` is not a journey: it installs unreel as on a fresh Mac, in a scratch home with the Xcode tools and Homebrew out of reach, from a release faked on disk, then reads `en-video` and `he-video`. It holds the turn for 15 to 30 minutes and downloads 4.6 GB, so run it only when the maintainer asks. Its docstring says how.

Keep the map honest with `/maintain-verification-skill`.
