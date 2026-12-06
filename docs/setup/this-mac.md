# Use it from this Mac

Your agent runs on the same Mac as unreel, and reaches it through the MCP
server, `unreel mcp`. The agent starts the server when it needs it and
closes it when done. Nothing stays running. Its MCP tools, `read`, `show`,
`pictures`, `list`, `status`, `flag`, `flags`, `log`, `stats`,
`stop`, `settings` and `settings_set`, each run one `unreel` command, and
`pictures` also shows the agent a record's pictures as images.

**You need:** unreel set up on this Mac, as
[Set up unreel on your Mac](mac.md) says.

Pick your agent:

| Agent | Gets | Tried |
|---|---|---|
| [Claude Code](#claude-code) | the plugin: the server and the skill | the plugin through the marketplace, in a clean profile: connected, its MCP tools listed, and a YouTube video read through it. The server line: connected |
| [Claude Desktop](#claude-desktop) | the server | the server in its config: connected, its MCP tools, and `status` from a chat. Its Settings, Developer path is untried |
| [Codex](#codex) | the plugin | the plugin from unreel's marketplace, and the server alone: both listed by `codex mcp list`. A session is untried: it needs a ChatGPT login |
| [Cursor](#cursor) | the skill and the server | the server, through Cursor's CLI: ready, its MCP tools listed. The editor and the skill are untried |
| [Antigravity](#antigravity) | the skill and the server | `agy mcp add` writes the server. A session using it is untried |
| [Grok Build](#grok-build) | the server | `grok mcp doctor`: its MCP tools, and `status` from `grok -p` |
| [Any other agent with a shell](#any-other-agent-with-a-shell) | a prompt that points it at the skill | untried |

Untried means written from the agent's own docs and unreel's code, but not
yet run end to end. Each section links the docs it follows. Tell us in an
issue if it works, or what you had to change.

Add unreel once per agent: the plugin or the server line, never both. With
both, the agent sees every MCP tool twice.

## Check it worked, in any agent

Start a new session and ask:

```text
Use unreel's status tool and tell me what it says.
```

**It worked when** the agent calls the `status` MCP tool and tells you the
worker is `idle` and nothing is `missing`. Then try a link:

```text
Read https://www.youtube.com/watch?v=PN-iD6VTmyc with unreel and tell me what it says about the Moon.
```

## Claude Code

1. In Claude Code, add the marketplace and install the plugin:

   ```text
   /plugin marketplace add BenEpstein/unreel
   /plugin install unreel@unreel
   ```

   Or the same from a terminal, `claude plugin marketplace add BenEpstein/unreel`
   and `claude plugin install unreel@unreel`.

2. Start a new session, so it loads the plugin.
3. Run `/mcp`. **It worked when** it lists unreel's server as connected. From
   a terminal:

   ```console
   $ claude plugin marketplace add BenEpstein/unreel
   Adding marketplace…
   ...
   ✔ Successfully added marketplace: unreel (declared in user settings)
   $ claude plugin install unreel@unreel
   Installing plugin "unreel@unreel"...✔ Successfully installed plugin: unreel@unreel (scope: user)
   $ claude mcp list
   Checking MCP server health…

   plugin:unreel:unreel: /bin/sh -c [ -x "$HOME/.local/bin/unreel" ] || { echo "unreel is not installed on this Mac: see Install at https://github.com/BenEpstein/unreel" >&2; exit 1; }; exec "$HOME/.local/bin/unreel" mcp - ✔ Connected
   ```

The plugin gives the `watch` skill and the server with its
MCP tools. With no `~/.local/bin/unreel`, the server stops at once and
says `unreel is not installed on this Mac`.

**The server alone**, with no skill, from a terminal:

```text
claude mcp add --scope user unreel -- ~/.local/bin/unreel mcp
```

**It worked when** `claude mcp list` shows it connected:

```console
$ claude mcp add --scope user unreel -- ~/.local/bin/unreel mcp
Added stdio MCP server unreel with command: /Users/you/.local/bin/unreel mcp to user config
$ claude mcp list
Checking MCP server health…

unreel: /Users/you/.local/bin/unreel mcp - ✔ Connected
```

**Undo:** `/plugin uninstall unreel@unreel`, then
`/plugin marketplace remove unreel`. For the server alone:
`claude mcp remove --scope user unreel`.

## Claude Desktop

Claude Desktop's chat reads local MCP servers from one config file
([its docs](https://modelcontextprotocol.io/docs/develop/connect-local-servers)).

1. In Claude Desktop, open Settings, then Developer, then Edit Config. It
   opens `~/Library/Application Support/Claude/claude_desktop_config.json`.
2. Add `unreel` under `mcpServers`, with your own user name in the path. A
   file with nothing else in it reads:

   ```json
   {
     "mcpServers": {
       "unreel": { "command": "/Users/you/.local/bin/unreel", "args": ["mcp"] }
     }
   }
   ```

3. Quit Claude Desktop fully, with Cmd+Q, and open it again.

**It worked when** unreel is among the chat's connectors: in the message
box, click +, then Plugins, then Connectors:

![Claude Desktop's message box menu: +, Plugins, Connectors, unreel on](../images/setup/claude-desktop-local.png)

Then the [check above](#check-it-worked-in-any-agent) passes. Claude
Desktop's log says the same:

```console
$ grep unreel ~/Library/Logs/Claude/main.log
... [info] [LocalMcpServerManager] Connected to unreel (<n> tools)
```

If it is missing, `~/Library/Logs/Claude/mcp*.log` says why. With
[the claude.ai connector](cloud.md) added too, the list has both: turn one
off, or each MCP tool comes twice.

Untried: whether Claude Desktop shows the model a record's pictures that the
`pictures` MCP tool sends.

**Undo:** delete the `unreel` entry, then quit and open Claude Desktop again.

## Codex

From Codex's [MCP docs](https://learn.chatgpt.com/docs/extend/mcp?surface=cli)
and its CLI's source.

1. In a terminal:

   ```text
   codex plugin marketplace add BenEpstein/unreel
   codex plugin add unreel@unreel
   ```

2. Start a new Codex session.

**It worked when** `codex mcp list` names the plugin's server:

```console
$ codex plugin add unreel@unreel
Added plugin `unreel` from marketplace `unreel`.
...
$ codex mcp list
Name    Command  Args                                   Env  Cwd  Status   Auth
unreel  /bin/sh  -c exec "$HOME/.local/bin/unreel" mcp  -    -    enabled  Unsupported
```

Then the [check above](#check-it-worked-in-any-agent) passes. `Auth
Unsupported` is right: the server runs on this Mac and needs no sign in.

**The server alone:**

```console
$ codex mcp add unreel -- ~/.local/bin/unreel mcp
Added global MCP server 'unreel'.
$ codex mcp list
Name    Command                         Args  Env  Cwd  Status   Auth
unreel  /Users/you/.local/bin/unreel    mcp   -    -    enabled  Unsupported
```

**Undo:** `codex plugin remove unreel@unreel`, then
`codex plugin marketplace remove unreel`. For the server alone:
`codex mcp remove unreel`.

## Cursor

Cursor has no unreel plugin. It gets the skill and the server apart.
Cursor's MCP docs now live at
[docs.grok.com](https://docs.grok.com/build/agents-window/mcp).

1. The skill, for every project, with the
   [skills CLI](https://github.com/vercel-labs/skills). `DO_NOT_TRACK=1` keeps
   its usage data off:

   ```text
   DO_NOT_TRACK=1 npx skills add BenEpstein/unreel -g -a cursor
   ```

2. The server: in `~/.cursor/mcp.json`, for every project, or
   `.cursor/mcp.json` in one project, with your own user name in the path:

   ```json
   {
     "mcpServers": {
       "unreel": { "command": "/Users/you/.local/bin/unreel", "args": ["mcp"] }
     }
   }
   ```

3. Approve it: Cursor asks the first time, or in Cursor's older CLI run
   `cursor-agent mcp enable unreel`.

**It worked when** Customize, MCPs lists `unreel` as on. In the CLI:

```console
$ cursor-agent mcp list
unreel: ready
$ cursor-agent mcp list-tools unreel
Tools for unreel (<n>):
- flag (id, note, at)
- flags ()
- list (state, suspect, last)
...
```

**Undo:** remove `unreel` in Customize, MCPs, or delete its entry, then
`DO_NOT_TRACK=1 npx skills remove watch -g -a cursor`.

## Antigravity

Antigravity has no unreel plugin either.

From Antigravity's [MCP](https://antigravity.google/docs/mcp) and
[skills](https://antigravity.google/docs/skills) docs.

1. The skill, which lands in `~/.gemini/config/skills/`:

   ```text
   DO_NOT_TRACK=1 npx skills add BenEpstein/unreel -g -a antigravity
   ```

2. The server, with Antigravity's CLI:

   ```text
   agy mcp add unreel ~/.local/bin/unreel mcp
   ```

   Or by hand: in the agent panel, open the `…` menu, MCP Servers, Manage MCP
   Servers, View raw config. It opens `~/.gemini/config/mcp_config.json`. Add
   the same `unreel` entry as Cursor's above.

**It worked when** `agy mcp list` names it, and Manage MCP Servers lists it:

```console
$ agy mcp add unreel ~/.local/bin/unreel mcp
Added MCP server "unreel" (stdio)
$ agy mcp list
NAME    TYPE   STATUS   COMMAND/URL
unreel  stdio  enabled  /Users/you/.local/bin/unreel mcp
```

**Undo:** `agy mcp remove unreel`, then
`DO_NOT_TRACK=1 npx skills remove watch -g -a antigravity`.

## Grok Build

xAI's terminal agent, `grok`, from its
[MCP docs](https://docs.grok.com/build/features/mcp-servers):

```text
grok mcp add unreel -- ~/.local/bin/unreel mcp
```

It writes `[mcp_servers.unreel]` into `~/.grok/config.toml`. **It worked
when** `grok mcp doctor` starts it and finds its MCP tools:

```console
$ grok mcp add unreel -- ~/.local/bin/unreel mcp
Added stdio MCP server 'unreel' with command: /Users/you/.local/bin/unreel mcp to user config
File modified: ~/.grok/config.toml
$ grok mcp doctor unreel
...
  unreel (stdio: /Users/you/.local/bin/unreel mcp)
    ✓ command found (/Users/you/.local/bin/unreel)
    ✓ server started (0.0s)
    ✓ handshake OK (protocol 2025-11-25)
    ✓ <n> tools discovered

Found 1 healthy, 0 failing.
```

Then the [check above](#check-it-worked-in-any-agent) passes, as it does
from a terminal:

```console
$ grok -p "Call the status tool of the MCP server named unreel and tell me the worker state and version, in two short lines." --always-approve
...
Worker: idle
Version: 0.1.0+1a2b3c4d5e6f
```

**Undo:** `grok mcp remove unreel`.

## Any other agent with a shell

An agent with no plugin or skill, such as a chat bot that can run commands,
gets this prompt:

```text
Read skills/watch/SKILL.md in https://github.com/BenEpstein/unreel and follow
it whenever I give you a video link or a media file, or ask about one I gave
you before. unreel is installed on this Mac at ~/.local/bin/unreel.
```

## From another Mac over ssh

An agent on another Mac that reaches this one over ssh with a key runs the
server as `ssh <host> .local/bin/unreel mcp`, in place of
`~/.local/bin/unreel mcp`.

## When it does not connect

- The server runs `~/.local/bin/unreel mcp`. On a Mac without unreel there,
  it does not start and the session goes on without it. Claude Code lists it
  as `Failed to connect`, Codex warns that its MCP client failed to start,
  and the Grok Build terminal app lists it as unavailable. Set up unreel
  first, as [mac.md](mac.md) says.
- `unreel mcp`, run by hand in a terminal, waits silently for
  an agent. That is right: press Ctrl+C to end it.
- Use `unreel mcp` here, not the `https://` address of
  [Use it from your other devices](other-device.md): over that address `read`
  takes links only, never a file, and with a Tailscale older than 1.104.1 unreel refuses
  every call that way from the Mac to itself.
