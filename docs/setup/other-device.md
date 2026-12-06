# Use it from your other devices

An agent on another device of yours, such as a laptop, can use unreel on
your Mac. It reaches the same MCP server over HTTPS, through your
[Tailscale](https://tailscale.com) network, your tailnet. Only your own
login, on one of your own devices, gets in.

The server starts on the first call and ends 60 s after the last. From
another device, `read` takes links only, never a file on that device, and
settings change only on the Mac itself.

**You need:**

- unreel set up on the Mac, as [Set up unreel on your Mac](mac.md) says.
- [Tailscale](https://tailscale.com/download) on the Mac and on the other
  device, both logged in as you.

Tried: Claude Code on a laptop and Grok Bot, each calling `status` over
Tailscale. The other agents below are untried.

## On the Mac

1. Check that Tailscale is connected:

   ```text
   tailscale status
   ```

   **It worked when** it lists this Mac and your other device, with your
   login. If your shell has no `tailscale`, skip this check: unreel finds
   the one inside the Tailscale app on its own.

   ```console
   $ tailscale status
   100.101.102.103  your-mac     you@  macOS  -
   100.101.102.104  your-laptop  you@  macOS  -
   ```

2. Turn on HTTPS for your tailnet: open
   [the DNS page](https://login.tailscale.com/admin/dns) of Tailscale's admin
   console, and under HTTPS Certificates, choose Enable HTTPS.

   ![Tailscale's DNS page, the HTTPS Certificates section](../images/setup/tailscale-https.png)

   Once it is on, the button reads Disable HTTPS, as here.

3. Turn it on. unreel calls this HTTPS server the door, a word you see in
   `unreel status` and `unreel log --via door`:

   ```text
   unreel setup --tailscale
   ```

   It checks Tailscale first, and stops with what to fix if something is
   missing. Then it runs `setup`, which finds everything already there.
   **It worked when** it ends with your Mac's address:

   ```console
   $ unreel setup --tailscale
   disk: 0 to download, 0.0 MB, and 118.7 GB free
   ...
   whisper.cpp: already built at 5eaee0c
   skipped, Hebrew is off: ...
   unreel-ocr: already built from this ocr.swift
   ggerganov/whisper.cpp/ggml-large-v3-turbo.bin@5359861: already here
   ggml-org/whisper-vad/ggml-silero-v5.1.2.bin@9ffd54a: already here
   ready. tools: /Users/you/.local/share/unreel  library: /Users/you/.local/share/unreel/library  command: /Users/you/.local/bin/unreel
   {"recheck": {"checked": 1, "busy": 0, "repaired": 0, "suspect": 0, "changed": 0, "rules": {}}}
   door: on at https://<your-mac>.<your-tailnet>.ts.net:8443/mcp
   ```

   Copy that address. It stays the same.

4. `unreel status` shows the door on, and the route as unreel's own:

   ```console
   $ unreel status
   {
    ...
    "door": {
     "address": "https://<your-mac>.<your-tailnet>.ts.net:8443/mcp",
     "route": "ours",
     "funnel_socket": false,
     "launch_agent": "loaded",
     "program": "/Users/you/.local/share/uv/tools/unreel/bin/python",
     "program_found": true
    },
    "funnel": "off",
    ...
   }
   ```

`setup --tailscale` adds one LaunchAgent, `unreel.door`, and one Tailscale
Serve route, on port 8443. It never touches another route, port 443 or your
tailnet policy. Running it again changes nothing.

## On the other device

Add the address as a server named `unreel`.

| Agent | Adds the server with | Tried |
|---|---|---|
| Claude Code | `claude mcp add --scope user --transport http unreel <address>` | yes: connected, and `status` |
| Codex | `codex mcp add unreel --url <address>`, which writes `[mcp_servers.unreel]` with `url` into `~/.codex/config.toml` | untried |
| Grok Build | `grok mcp add --transport http unreel <address>` | untried |
| Cursor | in `~/.cursor/mcp.json`: `{"mcpServers": {"unreel": {"url": "<address>"}}}` | untried |
| Antigravity | `agy mcp add unreel <address>`, which writes `"serverUrl"` into `~/.gemini/config/mcp_config.json` | the config it writes; a call is untried |
| Claude Desktop, claude.ai, the Claude phone apps | not this way: their connectors call from Anthropic's cloud, not from your device. Use [Use it from claude.ai and the Claude apps](cloud.md) | |

Add the skill on that device too, as
[Use it from this Mac](this-mac.md) says for each agent. In Claude Code,
the plugin's own server then shows `Failed to connect` beside the address
you added, since that device has no unreel: the address is the one that
works. In Codex and Grok Build, the address replaces the plugin's server.

**It worked when** a new session on that device passes this:

```text
Use unreel's status tool and tell me what it says.
```

In Claude Code, from a terminal on that device:

```console
$ claude mcp add --scope user --transport http unreel https://<your-mac>.<your-tailnet>.ts.net:8443/mcp
✔ Added HTTP MCP server unreel with URL: https://<your-mac>.<your-tailnet>.ts.net:8443/mcp to user config
$ claude mcp list
unreel: https://<your-mac>.<your-tailnet>.ts.net:8443/mcp (HTTP) - ✔ Connected
```

On the Mac, `unreel log --via door` shows each call with the device it came
from.

## Grok Bot

Grok Bot's Tailscale plugin joins the bot's computer to your tailnet, under
your own login, so unreel lets it in like any device of yours.

1. In Grok Bot, open Connect apps, then Manage, and find Tailscale. Add it
   if it is not there:

   ![Grok Bot's Connect apps, Manage: Tailscale and unreel Connected, the rest blurred](../images/setup/grok-bot-plugins.png)

   Open Tailscale and connect your tailnet, signed in as you. Its page then
   shows your account Connected:

   ![Grok Bot's Tailscale plugin page, the account Connected](../images/setup/grok-bot-tailscale-connected.png)

2. In a chat with a bot that has the plugin, send:

   ```text
   Add the MCP server https://<your-mac>.<your-tailnet>.ts.net:8443/mcp, named unreel. Then call its status tool and tell me what it says.
   ```

3. Grok Bot asks to let the bot use a connected app. Choose Allow:

   ![Grok Bot's Auto-review asks to allow a connected app, Allow boxed](../images/setup/grok-bot-door.png)

4. Give the bot unreel's skill, which says how to read a record and answer
   from it. Grok Bot takes no plugin, so the skill is added on its own. In
   the same chat, send:

   ```text
   Add a skill named watch, copied unchanged from https://raw.githubusercontent.com/BenEpstein/unreel/main/skills/watch/SKILL.md.
   ```

   Untried: written from unreel's skill, not yet run end to end.

**It worked when** the bot answers with unreel's `status`, and Manage lists
unreel as Connected, as above. On the Mac, `unreel log --via door` shows the
call from the bot's computer, named `grokbot-user-` and a number in
Tailscale's [Machines](https://login.tailscale.com/admin/machines).

## When it does not connect

- **On the Mac itself**, use [Use it from this Mac](this-mac.md), not this
  address. With Tailscale 1.104.1, a call from the Mac to itself carries your
  login, so the door lets it in as this Mac, but over the door `read` takes
  links only, never a file. An older Tailscale sent no login for it, and unreel
  refused it.
- **Refused, 403:** the call came without your login, from another person's
  device or a tagged device. On the Mac, `unreel log --via door` shows each
  refusal with the device and why.
- **The setup stops:** it names what to fix, such as Tailscale logged out,
  HTTPS off, or port 8443 of Serve held by another route.

## Undo

On the other device, remove the `unreel` server, as `claude mcp remove
--scope user unreel` does in Claude Code. On the Mac:

```text
unreel setup --no-tailscale
```

**It worked when** it prints `door: off`, then runs `setup` as usual:

```console
$ unreel setup --no-tailscale
door: off
funnel: off
disk: 0 to download, 0.0 MB, and 118.7 GB free
...
ready. tools: /Users/you/.local/share/unreel  library: /Users/you/.local/share/unreel/library  command: /Users/you/.local/bin/unreel
{"recheck": {...}}
```

It removes the LaunchAgent and unreel's own Serve route only, and turns off
[the Funnel for claude.ai](cloud.md) if it was on. Running it twice is safe.
