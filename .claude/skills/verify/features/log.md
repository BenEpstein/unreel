# The logs

`unreel log` with no record reads the audit log: one JSON line per command and MCP tool call, who ran it, its arguments and how it ended, the last 50 by default. Its filters keep the lines of one way in, device, command, record, time span or the refused and failed ones. `--of` reads another log: `library`, the library log's events of no record, such as a refused read; `door` and `funnel`, the door's and the Funnel node's own text. A record's own log is [read-library](./read-library.md)'s.

## Sub-features

- `log-audit`: `log` prints the audit log's last 50 lines, and `--last` another count.
- `log-filters`: `--via`, `--command`, `--record`, `--device`, `--since` and `--errors` keep only the lines they name.
- `log-of`: `--of library` prints the library's events of no record, `--of door` and `--of funnel` the door's and the Funnel node's own lines.
- `log-refused`: `--of` with a record and a `--since` that is no span are refused.

## How to get to it (user POV)

- `unreel log [--last N] [--via cli|mcp|door] [--device <device>] [--command <command>] [--record <id>] [--since 12h|7d|2w] [--errors]`
- `unreel log --of library [--since ...] [--last N]`, `unreel log --of door|funnel [--last N]`
- The MCP tool `log` with the same names; over the door, a cloud client reads only its own actions and record logs: [funnel](./funnel.md).

## Driving it with verify.py

Preconditions: a run is open in which [read-library](./read-library.md) and [settings](./settings.md) ran, with get-failure's playlist and YouTube post refused, and nothing else since. Call the `en-video` record's id `<en>`. It only reads: no job, no model, no network.

- **The audit log.** Run `verify.py unreel log audit -- log`. Exit 0, 50 JSON lines, each with `ts`, `call`, `via`, `device`, `command`, `outcome` and `ms`, in time order. Run `verify.py unreel log last -- log --last 3`: 3 lines, the last of them the `log` of the step before: a command's line is written when it ends.
- **One command.** Run `verify.py unreel log flag -- log --via cli --command flag --last 100`. Exit 0, 4 lines, all `via` `cli` and `command` `flag`: read-library's 2 flags and 2 lists. The flag of `<en>` keeps `at` 3.0 and never the note.
- **One record.** Run `verify.py unreel log record -- log --record '<en>' --last 100`. Exit 0, every line with `record` `<en>`, holding a `read`, its `_work` with `under` the read's `call`, a `show` and the `flag`.
- **Errors.** Run `verify.py unreel log errors -- log --errors --last 100`. Exit 0, every line `outcome` `refused` or `failed`: among them the playlist's and the YouTube post's `read`, `show-unknown`'s `show` with `error` `no record aaaaaaaaaaaaaaaa in <scratch library>`, and the refused `settings set` of [settings](./settings.md).
- **A device.** Run `verify.py unreel log device -- log --device 'funnel:nobody'`. Exit 0, no line.
- **Since.** Run `verify.py unreel log since -- log --since 12h --command settings --last 100`. Exit 0, every line `command` `settings`, each from this run.
- **The library log.** Run `verify.py unreel log library -- log --of library`. Exit 0, 2 lines, `id` null, `event` `request` and `decision` `refused`: the playlist and the YouTube post.
- **The door's and the Funnel node's.** Run `verify.py unreel log door -- log --of door --last 3` and `verify.py unreel log funnel -- log --of funnel --last 3`. Each exits 1, `no door log at <scratch>/tools/door.log` and `no funnel log at <scratch>/tools/funnel.log`: a run has its own tools folder, and no door or Funnel node of a run writes there. [funnel](./funnel.md) reads the live Funnel node's log with the installed `unreel`.
- **Refused.** Run `verify.py unreel log of-record -- log --of door '<en>'`. Exit 1, stderr `log <link or id> prints the record log. --of and --since, --via, --device, --command, --record, --errors, --last read the other logs: give them without a link or id`. Run `verify.py unreel log since-bad -- log --since 3x`. Exit 2, argparse's usage, then `argument --since: invalid span value: '3x'`.

## Gotchas

- `log` itself is a command, so each step adds its own line to the audit log once it ends: the next step sees it, the step itself never.
- A command argparse refuses has a line too, `command` null and `error` `exit 2`.
- `--of door` and `--of funnel` read the logs in the tools folder of the settings they run on. On the live settings they print text that holds callers' addresses: such a proof stays on this Mac.
