---
name: formal-checks
description: Check unreel's guard, the screen read beside the words, the turn and the queue, and the Instagram stamp in every order of their steps, not only the orders a test happens to run. TLA+ specs of guard.Job.run, kill_orphans and the turn against the macOS kernel, of the two tool slots and their summed peak, and of the turn, admission, the waiting jobs and stop, checked by TLC, and a Hypothesis stateful test of fetch._pace_instagram. Use when a change touches guard.py, wait_for_turn, take_turn, cli.request, admit, stop, screen.Beside, the Instagram pace or tests/formal/, when tests/test_formal.py says a digest changed, or to ask whether a race in these areas can happen.
metadata:
  internal: true
---

# Formal checks

A test runs the orders someone wrote. These checks run every order of the modelled steps (TLC), or thousands of generated orders of whole steps (Hypothesis). They are fast tests: no model, no network, any Mac.

| Check | File | What it holds |
|---|---|---|
| Guard | `tests/formal/Guard.tla`, `Guard.cfg` | `Job.run`, `kill_orphans` and the next worker's turn against the kernel's exit steps |
| Beside | `tests/formal/Beside.tla`, `Beside.cfg` | the words and the screen beside them: two threads, two tool slots, one summed peak |
| Turn | `tests/formal/Turn.tla`, `Turn.cfg` | the turn and the queue: requests admitted, workers waiting, a job forgetting another record, `take_turn`, `stop`, a check that finds a record's worker dead, a killed process |
| Instagram stamp | `tests/test_instagram_stamp.py` | `_pace_instagram`, the real code, on a fake clock |

## Run it

Once per Mac, TLC itself (Java comes from the `jdk4py` dev dependency):

```text
uv run --locked python tests/formal/tlc.py fetch
```

Every run of the tests checks them all: `uv run --locked pytest tests/test_formal.py tests/test_instagram_stamp.py` alone takes one to two minutes with `-n 4`, most of it the turn spec, the first time a spec or its config changes. A finished TLC run is kept in `~/.cache/unreel/tla/outcomes/`, by the spec, the config, TLC's jar, Java and the code that starts TLC, so a check of the same ones reads TLC's output again in milliseconds. To see TLC run, delete that folder. The guard spec has no bound, so TLC covers every state of it. The beside spec bounds the words to two whisper chunks and the screen to two Vision batches. The turn spec runs each request once, with `max_waiting` 2, under two bounds: a live save and a scratch job (`Turn.cfg`), and two requests for one live record beside one check of it for a dead worker (`Req = {1, 2}`, `Checks = {40}` in the test). The stamp test runs 300 fixed examples, which caught each weakening of `_pace_instagram` tried.

## Does a change touch it

`COVERED` in `tests/formal/tlc.py` lists each function a spec describes, with a digest of its code (its syntax tree, so a comment changes nothing) when the spec was last checked against it. A change to one fails `test_the_code_a_spec_describes_is_the_code_it_was_checked_against`, naming the function. That failure means: read the change against the spec, not "update the digest".

1. Open the spec and find the labels whose comments name the changed code.
2. If the code no longer does what a label says (a step added, removed, reordered, or one atomic step split in two), change the PlusCal, then run `uv run --locked python tests/formal/tlc.py translate`.
3. Run the formal tests.
4. Set the new digest.

`fetch._pace_instagram` has no digest: its test runs the real function.

## Read a result

Read every TLC result with the `/statechart` skill: a broken rule as its shortest path in plain words, a pass as a chart of the states. A failing test prints the path too, one numbered line per step: the label taken, the process that took it, and what it changed. `Kernel` steps are the kernel's, `Dies` a process killed outright. A broken `EveryWaitEnds` ends in a loop, its last line the step the behavior goes back to for ever, or with nothing changing for ever.

Then judge the path step by step against the code:

- **A modeling error:** a step the code cannot take in that order, or an atomic step the code splits. Fix the spec, never the rule.
- **A real bug:** every step can happen. Keep the rule. Report it with the path in the code's words, and fix it in its own small PR whose body carries the path. The fix behind `WaitWhenRefused` is the pattern.

Never weaken a rule or the model until it passes. A rule the code does not promise is a finding for the maintainer, not a quiet edit.

## A finding, until its fix merges

Give the fix a constant in the spec, the way `OrphansAfterTurn` is. The `.cfg` describes main's code: the constant as main has it, and the rule out of `INVARIANTS` with a `\*` comment naming the fix PR, so the other rules still check every run. When the fix merges, the digest of the code it changes fails: set the constant in the `.cfg`, move the rule back, and add the old value to `test_a_spec_finds_each_bug_it_is_for` as the bug it is for.

## The guard: what it holds

The kernel facts the spec rests on, from xnu-12377.121.6, are in the header of `Guard.tla`: the three steps of an exit (`proc_prepareexit`, `proc_exit` posting NOTE_EXIT, then the zombie `waitid` sees), why a refused exit wake means the exit has begun, when a pid comes back, and who holds the turn's flock. A crash of the worker (SIGKILL, the memory killer) can come at any step.

| Rule | In plain words | The harm if broken |
|---|---|---|
| `NoLostWake` | A tool that has exited is never waited on for a full sample | every tool run can lose 0.2 s |
| `ToolEndsWithRun` | When `Job.run` returns or raises, no process of its tool is left | a model left in memory beside the next job |
| `NoStrangerKilled` | `kill_orphans` never kills a group that is not the tool's | unreel kills some other program on the Mac |
| `RecordedOrphanEnds` | After a worker is killed outright, the next worker or `stop` ends every tool process `.child` names | a dead worker's tool holds the memory beside the next job |

Each rule is shown failing on a broken variant, in `test_a_spec_finds_each_bug_it_is_for`: the code before each fix (`WaitAfterWake`, `WaitWhenRefused`, `OrphansAfterTurn`), a pid without its start time (`StartTimeCheck`), and `os.kill` of the leader for `os.killpg` (`WholeGroup`). `WaitWhenRefused` and `OrphansAfterTurn` are bugs this spec found.

**Not promised, by design:** `OrphanEnds`, that no tool process at all outlives a killed worker. TLC breaks it two ways. A worker killed between `Popen` and the first `.child` write leaves a tool no file names. And a tool whose leader exits after starting a process, with the worker killed before the next sample records that process, leaves it unnamed; `kill_orphans` then cannot tell it from a stranger's group (`test_a_reused_pid_that_names_a_group_whose_leader_exited_is_not_killed`). Both need a SIGKILL of the worker inside a sample.

**Left out:** the second slot and the summed peak (the beside spec's), memory numbers, timing beyond "a sample outlasts the kernel's exit steps", a reboot (`.child` from another boot is never killed), `stop`'s scan of run files, a tool that leaves its group with `setsid`, `kill_orphans` beside a live job (a `.child` whose worker is alive is left alone, held by `test_child_of_a_live_worker_is_left_alone`), and a fork inside `killpg`: the kernel signals a snapshot of the group (`pgrp_iterate`, `bsd/kern/kern_sig.c`), so a child whose fork completes after the snapshot but before its parent dies is not signalled (`fork1` kills only a child whose parent died first, `bsd/kern/kern_fork.c`).

## The screen beside the words: what it holds

A whisper run that names English calls `Beside.language_known`, which starts the screen read on a second thread, in `Job.beside`'s slot. Both slots share one `_Peaks`. `Beside.take` or `call_off` ends the screen thread, and `_ocr` holds a screen model, Surya for Hebrew or the one `screen_model` names, and the pictures it picks by the speech, until the words end. A tool is one `Job.run` with its exit steps folded into one (the guard spec holds them for each slot); its footprint grows and is gone at its exit, its lifetime peak read at each sample. `unreel stop` can come at any step.

| Rule | In plain words | The harm if broken |
|---|---|---|
| `OneToolASlot` | A run never starts in a slot whose tool is still there | one slot's `.child` and peak overwrite the other's: an orphan `kill_orphans` cannot name, a peak left out of the sum |
| `OnlyScreenBesideWords` | Two tools at once only for the screen beside the words: its download or Vision beside Whisper | Surya beside Whisper, two models in memory; or two downloads, two Instagram reads at once |
| `ScreenEndsWithWords` | When the job leaves its words and screen, no screen tool or stored peak is left | a screen tool running beside the next stage, or a dead tool's peak counted against the next |
| `OverlapCaught` | Two tools whose footprints passed the limit together end in a memory failure, also on a stop | two models over the limit together and no tool told, when they rise and one ends within one sample (0.2 s) |

Each rule is shown failing on a broken variant, in `test_a_spec_finds_each_bug_it_is_for`: the screen in the words' slot (`OwnSlot`), Surya started before the words end (`SuryaWaitsForWords`), `call_off` without waiting for the screen thread (`ShutdownWaits`), no sample after the loop's last (`LastSample`), and an ended tool's peak dropped at its reap (`KeepGone`). `OverlapCaught` is a gap this spec found, closed by the last two.

The sum itself is one step under `_Peaks.lock`, so no order of steps can break it: `test_two_tools_at_once_are_held_to_the_jobs_memory_limit_together` in `tests/test_guard.py` holds it.

How `OverlapCaught` holds: `Job.run`'s `finally` reads the lifetime peaks of the tool's processes just before it kills them, so every tool's last sample comes after its last growth but the microseconds before the kill lands, also on a stop or a call off. One memory failure is raised there, after that sample, over whatever else was ending the run. A tool that ends beside a live one leaves its peak in `_Peaks.gone` until that one samples or ends. Of two tools that overlapped, the one that ends last samples after the other's final peak is stored or kept. TLC's path without either fix: the screen's download starts beside Whisper, both grow to 2 (4, over the limit of 3) before either samples, a stop ends both at their `Job.check`, and no sample sums the two. A memory failure of the screen thread fails the job through `Beside.take`; on a Hebrew chunk `call_off` drops the screen read, its failure with it, and the guard event alone tells of it.

**Assumes** the screen thread is the only one `language_known` starts, and `call_off` comes only after the words' last run, as `_pipeline` orders them. **Left out:** memory numbers and each tool's own limit (all tools here share one limit, as Vision, Whisper and yt-dlp do; Surya, with its own, never runs beside), the job's time limit (it ends a run as a stop does), a worker killed outright (the guard spec's `RecordedOrphanEnds` holds each slot), the frames and pictures the two threads write, what the screen reads, and the tools that run in each slot beside the modelled ones (ffprobe and ffmpeg's frame sampling in the screen's, ffmpeg's cut in the words', Vision again on upscaled frames after Surya).

## The turn and the queue: what it holds

`cli.request` takes the record's lock, and under `machine.admitting()` admits the request, checks `max_waiting` and starts the worker, which inherits the lock, then waits until the worker announces itself. The worker waits in `job.wait_for_turn`: a job of another library leaves the turn to a waiting live save, looks again once it has the lock, and runs `kill_orphans` each time round. `machine.take_turn` takes the turn now for setup, update, uninstall, `verify.py guarded` and `fresh_mac`, then runs `kill_orphans`, or refuses. Its `kill_orphans` ends a process a killed worker's tool started without the turn's fd: that is the guard spec's `OrphansAfterTurn`, held for `take_turn` by `test_a_command_that_takes_the_turn_now_ends_the_tool_a_killed_worker_left`. `unreel stop` signals the live library's runs until no run file and no record lock is left, then runs `kill_orphans`. `show`, `list`, `status` and a read that waits check a record through `Record.fail_if_worker_died`, which takes the record's lock and marks a record still running as crashed. Any process but stop can be killed at any step, one per path: the kernel drops its flocks, and a worker killed while its tools run can leave a tool holding the turn's fd, which ends by itself, never (a hung tool), or by `kill_orphans`.

| Rule | In plain words | Where it lives | The harm if broken |
|---|---|---|---|
| `OneJob` | One job holds the Mac: a worker, a command that took the turn now, or the tool a killed worker left | `machine.turn_file()`, a flock; `Job.run` passes its fd to the tool; CLAUDE.md, docs/how-it-works.md, What runs on your Mac | two models in memory beside the rest of the Mac's work |
| `LiveGoesFirst` | A live save waiting when a job of another library takes the turn never waits behind that job | `wait_for_turn`'s look again; AGENTS.md "The live library goes first" | a save waits through a whole benchmark or scratch job |
| `TakeNowLeavesWaitingJobs` | A command that takes the turn now keeps it only when no job waits or is being admitted | `machine.take_turn` | setup builds, or a guarded model runs, in front of a waiting save |
| `CrashedMeansDead` | a request or a check marks a record crashed only when its worker is dead | `store.admit`, `Record.fail_if_worker_died`, and `_start_worker` passing the record lock | a running job marked crashed and retried beside itself |
| `EndIsKept` | A check never writes crashed over the end a worker wrote | `Record.fail_if_worker_died` reading the status again once it has the lock | a finished record shown as crashed |
| `WaitingCapped` | Never more than `max_waiting` jobs wait, but one more for each request killed while its worker starts | `_refuse_past_caps`, and `_start_worker` waiting for the announce | more jobs queued than the cap |
| `StopEndsWhatItFound` | `unreel stop` returns only when every worker of the live library alive at its start has ended | `job.stop`: run files and record locks | a job runs on after stop said it ended |
| `NeverForgetsAJobsRecord` | A job's start forgets another record, never the record of a worker still alive | `Record.forget` taking the record lock, and `_start_worker` passing it | a record deleted under the job that is writing it |
| `EveryWaitEnds` | Every job that waits for the turn ends | `wait_for_turn`'s loop: a live save never yields, `kill_orphans` each time round; docs/how-it-works.md, What runs on your Mac | a save waits for ever behind a dead worker's tool, or a turn taken and given back |

`EveryWaitEnds` assumes each live process keeps taking steps (weak fairness); a killed process and a hung tool get none.

Each rule is shown failing on a broken variant, in `test_a_spec_finds_each_bug_it_is_for`: a tool without the turn's fd (`ToolHoldsTurn`: `take_turn` starts beside the orphan), no look again once the turn is had (`LiveRecheck`, the code before that look), no first look (`LiveFirst`: the scratch job takes and gives back the turn each time the live save tries it), a live save that yields to itself (`LiveNeverYields`), `kill_orphans` only once the turn is had (`OrphansWhileWaiting`), `take_turn` blind to a waiting job (`TakeLooks`, `guarded` before it looked) or looking outside admission (`TakeAdmits`), the record lock kept from the worker (`PassLock`), no wait for the announce (`AwaitAnnounce`), a check that takes no lock (`CheckLocks`) or trusts the status it read before it (`CheckAgain`), and stop that reads run files only (`StopProbes`). TLC found no bug in main's code.

**Not promised, the guard spec's `OrphanEnds`:** a worker killed between `Popen` and its first `.child` write, or after its tool started a process that inherited the fd and before a sample named it, leaves a process holding the turn that no file names. `kill_orphans` cannot end it, so if it hangs, every job waits for it: `EveryWaitEnds` holds only for a tool `.child` names, as the spec models.

**Not promised, accepted:** `stop` probes each record's lock with `try_lock`, so a request of a failed record that comes during the probe answers `already_running`; the spec takes stop's look as one step and does not show it. A request or a `forget` that comes while a check holds a dead worker's record answers `already_running` or busy; the request's own wait then finds the crash. A request killed while its worker starts lets `max_waiting` be passed by one, as `WaitingCapped` says.

**Not promised, by design:** an order among waiting jobs. `try_lock` is no queue, and with requests that keep coming a job of another library waits as long as live saves keep coming. The spec runs each request once.

**Left out:** a request that finds the record locked and no status yet (it waits until the first call writes one, or takes the lock and admits the link itself once that call ends without one, refused or killed: no bound has two first requests for one new record), the benchmark run's own file (`take_turn` refuses while one is alive, stop ends it), `hooks/check.py`'s update turn (the same look, waiting), `update` holding admission through its install, `setup` refusing under admission to save a model switch while a job waits (`setup._commit`), `max_waiting_per_device`, `admit`'s lang and reread rules, and the events each step writes.

## The Instagram stamp: what it holds

**Rule:** any two Instagram reads, across every library on the Mac, are at least the reading library's `instagram_gap_s` apart. **Harm:** Instagram blocks the whole home connection for hours.

The rules of the machine: a job of either library reads an Instagram link (the real `_pace_instagram`, then the read, which takes time), a job ends before its read (its time limit falls inside the wait, or it dies after the stamp), time passes, the stamp file is lost. It is shown failing on two scratch changes: the stamp written before the wait, and a lost stamp read as 0.

**Assumes** the reads come one at a time, which the turn makes so (`OneJob` in the turn spec). **Left out:** the wall clock jumping; a second Mac sharing the folder; a library that sets `instagram_gap_s` under 15 in its file by hand, which `unreel settings set` refuses; the time from the stamp to the request, taken as none, so a slow start to one read and a quick start to the next could bring the requests closer than the gap by that difference; and a Ctrl-C inside the wait, which leaves before the stamp as the time limit does.

## Coverage record

`COVERED` in `tests/formal/tlc.py` is the record: each function a spec describes, and its digest when last checked. TLC 1.7.4, pinned by SHA-256 in `tests/formal/tlc.py`. Hypothesis and jdk4py are pinned in `uv.lock`.
