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
Guides 2 to 4 say which agents were tried.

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
