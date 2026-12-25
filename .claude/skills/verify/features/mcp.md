# The MCP server

An agent starts `unreel mcp` and calls its MCP tools over stdio: each runs one `unreel` command on the same library and passes its JSON on. `read` reads a file or a link, `show` gives the record, cut to a time span when asked, `pictures` shows the record's slides to the agent as images, `flag` works as the command does, and a refusal comes back as a tool error with the command's own text. The server ends when the agent closes it.

## Sub-features

- `mcp-read` starts a read and answers the record's JSON, `running` past its `wait`, 50 s by default, and at once with `wait` 0.
- `mcp-show` gives the record, waiting for a running one as `read` does, and with `from` and `to` only its lines and pictures in that span: seconds for a video, items for a post or PDF.
- `mcp-pictures` gives each asked picture as a JPEG image after a line with its `from` and `to`.
- `mcp-flag` prints what `flag` prints.
- `mcp-library`: `list`, `flags`, `status` and `stats` answer as their commands do.
- `mcp-refused` gives a refusal as a tool error with the command's text.
- `mcp-audit`: each MCP call leaves an audit line, and the command it ran a line under it; `log` with no id reads them back.
- `mcp-agent`: a real agent, Claude Code, sees a picture through the server and reads it.

## How to get to it (user POV)

- `claude mcp add --scope user unreel -- ~/.local/bin/unreel mcp`, or the line for another agent in `docs/setup/this-mac.md`.
- The agent then calls `read`, `show`, `pictures`, `flag` and the rest by name.

## Driving it with verify.py

Preconditions: a run is open in which `en-video` was not read yet (see the README's driving conventions). It reads one made file, so it needs no network, and one job of Whisper and Vision.

`verify.py mcp <journey> <label> -- <MCP tool> '<arguments as one JSON object>'` starts `.venv/bin/unreel mcp` on the scratch library through the MCP SDK's own client, calls one MCP tool and keeps the answer like `verify.py unreel`: the text as `stdout`, a tool error as `stderr` with exit 1, and each image as a JPEG beside the step's JSON in the proof.

- **Make the file.** Run `verify.py media en-video`.
- **Answer at once.** Run `verify.py mcp mcp read-wait-0 -- read '{"source": "<path>", "lang": "en", "wait": 0}'`. Exit 0 in about a second, `state` `running` and the record's `id`. Then `verify.py mcp mcp show-running -- show '{"id": "<id>", "wait": 1}'`: `state` `running` after about a second. Then `verify.py mcp mcp show-waits -- show '{"id": "<id>"}'`: it answers when the job ends, `state` `done`. `running` means the 50 s ran out: the same step again. Then `verify.py mcp mcp read-wait-51 -- read '{"source": "<path>", "wait": 51}'`: exit 1, a tool error, and no command ran.
- **Read it.** Run `verify.py mcp mcp read -- read '{"source": "<path>", "lang": "en"}'`. Exit 0, `state` `done`, `metadata.title` `en-video`. `running` means the 50 s ran out: the same step again polls.
- **Check it.** Run `verify.py check mcp <id> --state done --transcript-has 'kettle' --screen-has 'apple-vision:elephants' --pictures 4`. All `PASS`.
- **Show it.** Run `verify.py mcp mcp show -- show '{"id": "<id>"}'`. Exit 0, one JSON object: `transcript` holds `kettle`, `pictures` lists 4, with `from` 0, 0, 2 and 4 and `to` 0, 2, 4 and 6.
- **Show a span.** Run `verify.py mcp mcp show-span -- show '{"id": "<id>", "from": 3, "to": 5}'`. Exit 0, `pictures` lists 2: `from` 2 `to` 4, and `from` 4 `to` 6.
- **See a picture.** Run `verify.py mcp mcp pictures -- pictures '{"id": "<id>", "times": [3]}'`. Exit 0, the line `{"from": 2.0, "to": 4.0}` and one image kept as a JPEG in the proof, the card with `elephants` and `4729` on it.
- **Flag.** Run `verify.py mcp mcp flag -- flag '{"id": "<id>", "at": 3, "note": "verify: mcp flag"}'`. Exit 0, `{"flagged": "<id>", "at": 3.0, "note": "verify: mcp flag"}`.
- **The library.** Run `verify.py mcp mcp list -- list '{"state": "done"}'`. Exit 0, one JSON line per `done` record, `<id>` among them. Run `verify.py mcp mcp list-last -- list '{"last": 1}'`: one line, `id` `<id>`, `title` `en-video`. Run `verify.py mcp mcp flags -- flags '{}'`: one line, `<id>` at 3.0 with the note `verify: mcp flag`. Run `verify.py mcp mcp status -- status '{}'`: `records` counts every `done` record of the run and `flags` is 1. Run `verify.py mcp mcp stats -- stats '{"since": "1d", "by": "day"}'`: `now.failed` 0, `trend.by` `day`, `attention` empty.
- **Refused.** Run `verify.py mcp mcp show-unknown -- show '{"id": "aaaaaaaaaaaaaaaa"}'`. Exit 1, stderr `no record aaaaaaaaaaaaaaaa in <scratch library>`, with nothing before it.
- **The audit log.** Run `verify.py mcp mcp audit -- log '{"via": "mcp", "last": 100}'`. Exit 0, one JSON line per action. Each MCP call above has a line with `agent` `mcp`, its tool as `command` and `under` null, and the command it ran a line whose `under` is that call's `call`. `flag`'s lines keep `id` and `at`, never the note. `show-unknown`'s call is `refused` with `error` `no record aaaaaaaaaaaaaaaa in <scratch library>`.
- **Its errors.** Run `verify.py mcp mcp audit-errors -- log '{"errors": true}'`. Exit 0, only the lines whose `outcome` is `refused` or `failed`: `read-wait-51`'s call, `failed` with `error` `wait: Input should be less than or equal to 50` and no command under it, and the `show-unknown` call and its command, `refused`.
- **An agent sees it.** Write `<proof>/mcp/claude.json` as `{"mcpServers": {"unreel": {"command": "<checkout>/.venv/bin/unreel", "args": ["mcp"], "env": {"UNREEL_SETTINGS": "<the run's settings>"}}}}`, the settings path from `init`. Run `claude -p "Call the pictures MCP tool of unreel on record <id> at 3 seconds. Answer only with the number you see on the picture." --strict-mcp-config --mcp-config <proof>/mcp/claude.json --allowedTools mcp__unreel__pictures > <proof>/mcp/claude.txt`. The answer is `4729`: a number only the picture holds, never the transcript.

## Gotchas

- The prompt of `claude -p` comes before `--allowedTools`, which takes every word after it as a tool name.
- Each step starts its own server, as an agent's MCP client does at start, and the server ends with the step.
- The made video's card shows the same text for its whole length, so every picture holds `elephants` and `4729`; the span checks lean on the `from` and `to` only.
- `claude -p` uses the Mac's Claude Code login and the network: that step is the only one that leaves the Mac. It sends the picture of the made card, nothing private.
