# Set up unreel

unreel runs on one Mac. Set it up there first, then connect your agents from
wherever they run. Each guide has numbered steps, what you see when it
worked, and how to undo it.

```mermaid
flowchart LR
    subgraph mac["Your Mac"]
        unreel["unreel<br/>models and library"]
    end
    local["An agent on this Mac<br/>Claude Code, Codex, Cursor"] -- "starts it, no network" --> unreel
    device["An agent on your laptop<br/>or another device of yours"] -- "Tailscale, your login" --> unreel
    cloud["claude.ai, the Claude apps,<br/>Claude Code on the web"] -- "Tailscale Funnel, a token" --> unreel
```

| Guide | For |
|---|---|
| 1. [Set up unreel on your Mac](mac.md) | everyone, first: the command, its tools and models |
| 2. [Use it from this Mac](this-mac.md) | Claude Code, Claude Desktop, Codex, Cursor, Antigravity, Grok Build on the same Mac |
| 3. [Use it from your other devices](other-device.md) | an agent on your laptop or another device, or a Grok Bot, over Tailscale |
| 4. [Use it from claude.ai and the Claude apps](cloud.md) | claude.ai, the Claude apps and Claude Code on the web, over Tailscale Funnel |
| [Uninstall](uninstall.md) | removing all of it, your records kept |

Each guide needs the ones before it: 3 needs the Mac set up, and 4 needs 3.

## Which agents were tried

| Where you use your agent | Start here | Tried |
|---|---|---|
| Claude Code, on the Mac with unreel | [Install the plugin](this-mac.md#claude-code) | yes: the plugin through the marketplace, and a read through it |
| Claude Desktop, on that Mac | [Add the server to its config](this-mac.md#claude-desktop) | yes: `status` from a chat |
| Codex, on that Mac | [Install the plugin](this-mac.md#codex) | the plugin and its server added. A session is untried |
| Cursor, on that Mac | [Add the skill and the server](this-mac.md#cursor) | the server, through Cursor's CLI: ready. The editor is untried |
| Antigravity, on that Mac | [Add the skill and the server](this-mac.md#antigravity) | the server's config, written by `agy mcp add`. A session is untried |
| Grok Build, on that Mac | [Add the server](this-mac.md#grok-build) | yes: `status` from `grok -p` |
| Any other agent with a shell, on that Mac | [Give it a prompt](this-mac.md#any-other-agent-with-a-shell) | untried |
| Any of these on your laptop or another device of yours | [Use it from your other devices](other-device.md) | Claude Code on a laptop: `status`. The others are untried |
| Grok Bot, with its Tailscale plugin | [Grok Bot](other-device.md#grok-bot) | yes: `status` and a `read` |
| claude.ai, the Claude apps, Claude Code on the web | [Use it from claude.ai and the Claude apps](cloud.md) | the claude.ai connector: yes. The apps and Claude Code on the web are untried |

Untried means written from the agent's docs and unreel's code, not yet run
end to end.

## Let your agent set it up

Paste this into your agent on the Mac. It runs the guides step by step,
checks each, and stops only for what only you can do. Keep the parts you
want in the second line:

```text
Set up unreel on this Mac by its guides in https://github.com/BenEpstein/unreel/tree/main/docs/setup.
I want: this agent connected, my other devices over Tailscale, claude.ai over Tailscale Funnel.

- Read each guide before you run it, and follow it step by step: mac.md first,
  then this-mac.md for the agent you are, then other-device.md and cloud.md
  only if I want them.
- First tell me, in one message, what you will install and download, then go
  on without asking again.
- After each step, run its "It worked when" check and show me the output. If
  a check fails, stop and show me why. Do not work around it, and do not skip it.
- Never use sudo. Stop and ask me only for what only I can do: a password,
  the tailnet policy lines (show me the exact lines to paste), the Tailscale
  sign-in link, and the claude.ai connector. Show me the claude.ai token
  once, for the connector, and write it nowhere else.
- End with a table: each step, done or not, and what its check printed.
```
