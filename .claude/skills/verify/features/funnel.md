# The Funnel node, from claude.ai

The Funnel node is unreel's own tailnet node, always on, at `https://unreel.<tailnet>.ts.net/mcp` through Tailscale Funnel. It passes on only `POST /mcp` from the networks in `funnel_from`, Anthropic's, to the door's Funnel socket, where only a cloud client's token gets in. claude.ai, the Claude apps and Claude Code on the web reach unreel through it as the connector the owner added with that token: `read` takes links only, `settings_set` is refused, and a cloud client reads only its own actions and record logs. This is the live route: [door](./door.md) proves the door's checks on a scratch library, this file the route itself.

## Sub-features

- `funnel-claude`: claude.ai's connector calls a tool through the node, it is answered, and the live audit log has its line with `via` `door` and `device` `funnel:claude-ai`.
- `funnel-own-log`: a cloud client's `log` gives only its own actions, and `log` of the door's log is refused.
- `funnel-from`: a caller outside `funnel_from` is refused by the node before the door, and the node's log says so.
- `funnel-read`: a `read` of a link from a claude.ai chat runs and ends `done`. The owner's step.
- `funnel-settings`: `settings_set` from claude.ai is refused. The owner's step.
- `funnel-off`: `setup --no-funnel` stops the node and signs it out, and `setup --tailscale --funnel` brings it back. The owner's step.

## How to get to it (user POV)

- [docs/setup/cloud.md](../../../../docs/setup/cloud.md): `unreel setup --tailscale --funnel`, `unreel token claude-ai`, then the connector in claude.ai with the token as `x-api-key`.
- `unreel status` shows `funnel` and `cloud_clients`; `unreel log --of funnel` the node's own lines.

## Driving it with verify.py

Preconditions: the owner turned the door and the Funnel node on, `unreel status` shows `funnel.running` true, and this session has claude.ai's unreel connector (in Claude Code, the `mcp__claude_ai_unreel__*` tools). These steps call the live route as a client and run no job: no run needs to be open, and nothing here is a `verify.py` step, since the helper drives only a scratch library. Never call `read`, `flag`, `stop`, `show`, `pictures` or `settings_set` through the connector from a run: they write to the live library or settings, or mark a record read.

- **Status through the node.** Call the connector's `status`. Its answer has the live `version`, `funnel.running` true and `cloud_clients` holding `claude-ai`. Then `~/.local/bin/unreel log --via door --device 'funnel:claude-ai' --last 2`: the call's line, `command` `status`, `outcome` `answered`, and the `status` command it ran with `under` that call's `call`. `~/.local/bin/unreel log --of door --last 3` exits 0 with at most 3 lines of the live door's own text, no JSON.
- **Its own log only.** Call the connector's `log` with `of` `door`. A tool error: `refused: funnel:claude-ai reads only its own actions, never the door log`. Call `log` with `last` 3: every line `device` `funnel:claude-ai`, the refused call among them with `outcome` `refused`.
- **Outside funnel_from.** Find the node's public address with `dig +short @1.1.1.1 unreel.<tailnet>.ts.net A`, then `curl -sS -m 30 --resolve 'unreel.<tailnet>.ts.net:443:<that address>' -X POST -H 'content-type: application/json' --data '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' 'https://unreel.<tailnet>.ts.net/mcp'`. It fails at the TLS handshake (curl exit 35): this Mac's public address is not in `funnel_from`. `~/.local/bin/unreel log --of funnel --last 1` names it: `refused callers outside -from, such as <this Mac's public address>`. The node writes each kind of line at most once a minute, so after another refusal in that minute the line comes up to a minute later, or names the other caller with `and <n> more of this kind`.
- **A read from claude.ai.** The owner's step, in a claude.ai chat with the unreel connector on: "Read https://www.youtube.com/watch?v=PN-iD6VTmyc with unreel". The answer is `state` `done` with the video's words, and `unreel log --device 'funnel:claude-ai' --command read --last 2` has the call `answered`. It writes a record to the live library.
- **Settings refused.** The owner's step, in the same chat: ask it to set `keep_days` to `forever` with `settings_set`. A tool error, `refused: settings change only on this Mac, never over the door. On the Mac: unreel settings set -- <name> <value>`, and the settings file is unchanged.
- **Off and on.** The owner's step, with them at the Mac: `unreel setup --no-funnel` prints `funnel: off` and that Tailscale keeps the signed out device, `unreel status` shows `funnel` `off`, and the connector's calls fail. Remove the old `unreel` device in Tailscale's Machines page, or the node signed in next is named `unreel-1` and setup stops. Then `unreel setup --tailscale --funnel` brings it back, and the connector's `status` answers again.

## Gotchas

- From inside the tailnet the node's name resolves to its tailnet address, where nothing listens on 443: `curl` exits 7. Only the public address reaches Funnel, hence `--resolve`.
- The node's log and the live audit log hold the owner's devices and callers' addresses: they stay on this Mac, and a PR names only outcomes.
- Every connector call, and each `~/.local/bin/unreel log` here, adds a line to the live audit log. That is the audit log's job, not a change to the library. Like `status` in SKILL.md, `log` changes nothing else, so it runs outside the helper on the live settings.
- No step here is a `verify.py` step, so `cleanup`'s table lists this journey as not run: report its steps by hand.
