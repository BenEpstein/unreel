# The door

`unreel mcp --http` serves the same MCP tools over HTTP on 127.0.0.1, for Tailscale Serve to reach from the Mac owner's other devices. It answers only a request with the owner's `Tailscale-User-Login`, from an address Tailscale names as one of the owner's devices, or, on its Funnel socket, the unix socket the Funnel node reaches it through, a request whose `x-api-key` is a cloud client's token: anything else is a 403 with the reason. Another host than the Mac's own `ts.net` name, or on the Funnel socket the node's, is a 421. Over the door `read` takes links only. The audit log keeps a line with `via` `door` for each tool call, each 403 and each 500: the `device`, the MCP tool as `command`, and its `outcome`, `answered`, `refused` or `failed`, with the reason as `error`.

## Sub-features

- `door-owner`: the owner's login gets in, and a `read` of a link runs with the device named.
- `door-file`: a `read` of a file over the door is refused by the command, as a tool error.
- `door-another`: another login is refused, 403.
- `door-none`: no login is refused, 403.
- `door-cloud`: on the Funnel socket, a cloud client's token gets in, and a `read` of a link runs with `funnel:<client>` named.
- `door-funnel`: through Funnel, no token, a wrong one or a cancelled one is refused, 403.
- `door-settings`: `settings_set` over the door is refused as a tool error, and the settings file is unchanged.
- `door-cloud-log`: a cloud client's `log` of another log than its own actions is refused.

## How to get to it (user POV)

- `unreel setup --tailscale` writes the LaunchAgent `unreel.door`, in which launchd holds `127.0.0.1:8765` and starts `unreel mcp --http --launchd` on the first request, adds the Serve route `--https=8443` to it and prints the address. An agent on another device adds that address. `unreel setup --no-tailscale` turns it off, and `unreel status` shows `door`.
- `unreel setup --tailscale --funnel` also downloads, signs in and starts the Funnel node, and `unreel setup --no-funnel` stops it, signs it out and deletes its keys. `unreel token <client>` makes a cloud client's token and prints it once, and `unreel token <client> --cancel` cancels it.
- `unreel mcp --http` in a terminal runs the same server in the foreground, for debugging.
- This journey never touches Tailscale Serve, Funnel or launchctl and calls from this Mac alone: `setup --tailscale`, `--funnel`, their routes, the Funnel node, the call from another device or a cloud client, `--no-funnel` and `setup --no-tailscale` are the Mac owner's to run, with them there. The fast tests cover them with a fake `tailscale` and `launchctl`.

## Driving it with verify.py

Preconditions: a run is open in which the YouTube video was not read yet (see the README's driving conventions), Tailscale runs on this Mac and port 8765 is free: the step refuses otherwise. One step reads a 215 s YouTube video from its captions: one job of Vision, and the network.

`verify.py door --as owner|another|none|cloud [--key <token>] <journey> <label> -- <MCP tool> '<arguments as one JSON object>'` starts `.venv/bin/unreel mcp --http` on the scratch library in the environment the LaunchAgent gives it (its PATH, launchd's HOME and the rest, no TERM), calls one MCP tool with the headers Tailscale Serve would send (the Mac's `ts.net` name as the host, this Mac's own tailnet address, and the login `--as` names: the owner's, `someone-else@example.com`, or none; `cloud` sends what the Funnel node sends, on the door's Funnel socket, `run/door-funnel.sock` in the run's own tools folder: the node's name as the host and the public address `203.0.113.7`, no login; and `--key` as `x-api-key`), keeps the answer like `verify.py mcp`, then stops the server. A 403 is kept as stderr `HTTP 403: <reason>` with exit 1. The `via` `door` lines the step added to the scratch library's audit log follow on stderr. The owner's login, the Mac's names, the node's name, its address and the key are kept as `<owner>`, `<this Mac>.ts.net`, `<this Mac>`, `<the Funnel node>.ts.net`, `<this Mac's address>` and `<token>`.

- **The owner reads a link.** Run `verify.py door --as owner door owner -- read '{"source": "https://www.youtube.com/watch?v=PN-iD6VTmyc", "lang": "en"}'`. Exit 0, `state` `done`. An audit line with `device` `<this Mac>`, `command` `read`, `outcome` `answered`. `running` means the 50 s ran out: the same step again polls.
- **Check it.** Run `verify.py check door <id> --state done --transcript-has 'supermoon'`. All `PASS`.
- **A file is refused.** Run `verify.py media en-video`, then `verify.py door --as owner door file -- read '{"source": "<path>"}'`. Exit 1, stderr `refused <path>: a read over the door, from <device>, takes a link, never a file`, then an audit line with `outcome` `refused`.
- **Another login.** Run `verify.py door --as another door another -- status '{}'`. Exit 1, stderr `HTTP 403: refused: someone-else@example.com is not this Mac's owner`, and an audit line with `command` null and `outcome` `refused`.
- **No login.** Run `verify.py door --as none door none -- status '{}'`. Exit 1, stderr `HTTP 403: refused: no Tailscale-User-Login. The door is reached only through Tailscale Serve, by this Mac's owner`.
- **A cloud client's token.** Run `verify.py unreel door token -- token verify-cloud`. Exit 0, one JSON line with `client` `verify-cloud` and its `x-api-key`: the token, printed this once. It is kept beside the scratch settings, so the live door never reads it, and `cleanup` removes it.
- **A cloud client reads a link.** Run `verify.py door --as cloud --key <token> door cloud -- read '{"source": "https://www.youtube.com/watch?v=PN-iD6VTmyc", "lang": "en"}'`. Exit 0, `state` `done`. An audit line with `device` `funnel:verify-cloud`, `command` `read`, `outcome` `answered`.
- **Settings refused** (written 5 Dec 2026, not run yet: the live door held the port). Run `verify.py door --as owner door settings-set -- settings_set '{"name": "max_waiting", "value": "19"}'`. Exit 1, stderr `refused: settings change only on this Mac, never over the door. On the Mac: unreel settings set -- <name> <value>`. `verify.py unreel door settings -- settings` still shows `max_waiting` `source` `default`.
- **A cloud client's other logs** (not run yet, as above). Run `verify.py door --as cloud --key <token> door cloud-log -- log '{"of": "door"}'`. Exit 1, stderr `refused: funnel:verify-cloud reads only its own actions, never the door log`.
- **No token.** Run `verify.py door --as cloud door no-token -- status '{}'`. Exit 1, stderr `HTTP 403: refused: no x-api-key. Through Funnel the door lets in only a client's token`, and an audit line with `error` `refused: no x-api-key through Funnel from 203.0.113.7`.
- **A wrong token.** Run `verify.py door --as cloud --key guessed door wrong-token -- status '{}'`. Exit 1, stderr `HTTP 403: refused: the x-api-key is no client's token`.
- **A cancelled token.** Run `verify.py unreel door cancel -- token verify-cloud --cancel`, which prints `cancelled` `true`, then the cloud client's step again with `-- status '{}'`. Exit 1, stderr `HTTP 403: refused: the x-api-key is no client's token`.
- **Nothing left.** After the steps, `lsof -nP -iTCP:8765 -sTCP:LISTEN` prints nothing, and nothing listens on `run/door-funnel.sock`: a door stopped by a signal leaves the file, and the next door started by hand clears it.

## Gotchas

- The steps send the headers straight to 127.0.0.1, as Serve would for another device. The user docs say Serve sends no login for a request from the Mac to itself. On 5 Dec 2026, with Tailscale 1.104.1, a `status` call from this Mac to the live route was let in as `device` `<this Mac>`: the door lets in only the owner's login, so Serve sent it.
- While the owner's door is on, launchd holds 127.0.0.1:8765 and every `verify.py door` step refuses: `something already listens on 127.0.0.1:8765, maybe a real door`. The `token` steps and the others that are not `verify.py door` run. The journey runs in full only on a Mac whose door is off, and turning it off is the owner's step. [funnel](./funnel.md) calls the live route as a client meanwhile.
- Each step starts its own server and stops it, so a step never finds another's.
- A step starts the server by hand, outside launchd: it proves the LaunchAgent's environment, not the launchd start itself, its socket or the plist. That start is the maintainer's live test, with them there. The door launchd holds is off when `launchctl print gui/$UID/unreel.door` finds no such service: launchd's socket is root's, so `lsof` does not see it. `lsof` sees only a step's own server.
- The owner's `read` is a real job on a real link: the YouTube rules in the README of this map hold.
