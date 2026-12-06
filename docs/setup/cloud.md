# Use it from claude.ai and the Claude apps

claude.ai, the Claude apps and Claude Code on the web run in Anthropic's
cloud, not on your tailnet. They reach unreel through a small Tailscale
device of its own, named `unreel`, that Tailscale Funnel opens to the
internet at `https://unreel.<your-tailnet>.ts.net/mcp`. That device lets in
only the addresses in the setting `funnel_from`, Anthropic's published ones
by default, and unreel lets in only a client with its own token.

Once on, the `unreel` device runs all the time, until you turn it off. Your
Mac's own port 443 and its other Tailscale routes stay as they are.

**You need:**

- unreel on for your other devices, as
  [Use it from your other devices](other-device.md) says.
- the right to edit your tailnet's policy in Tailscale's admin console.

Tried: a claude.ai connector, added as below, calling `status`.

## 1. Save four lines in your tailnet policy, first

unreel never changes your tailnet policy. You paste these lines yourself,
and save them **before** you open the sign-in link of step 2. Signed in
first, the device is refused with `requested tags [tag:unreel] are invalid`.

Open [Access controls](https://login.tailscale.com/admin/acls/file) in
Tailscale's admin console. Merge these into what the policy has, with your
own login in place of `you@example.com`:

1. Your login owns the tag `tag:unreel`:

   ```json
   "tagOwners": {"tag:unreel": ["you@example.com"]}
   ```

2. The tag may use Funnel:

   ```json
   "nodeAttrs": [{"target": ["tag:unreel"], "attr": ["funnel"]}]
   ```

3. A test, so Tailscale refuses to save a policy that lets `unreel` reach
   your other devices:

   ```json
   "tests": [{"src": "tag:unreel", "deny": ["you@example.com:22", "you@example.com:443", "you@example.com:8443"]}]
   ```

4. The tag reaches no device: in `acls` and `grants`, make each
   `"src": ["*"]` into `"src": ["autogroup:member"]`, plus any tag of your
   own but `tag:unreel` that needs it, such as `tag:server`.

Save. Tailscale runs the test as it saves, and refuses the policy if the
`unreel` device could reach your devices.

## 2. Turn the `unreel` device on

```text
unreel setup --tailscale --funnel
```

unreel's own word for this device is the Funnel node: `unreel status` shows
it as `funnel`. The first time, `setup` downloads it, `unreel-funnel`, and
its licence notices from unreel's tools release, each checked by its hash. Then it
prints the four policy lines with your login, and Tailscale's sign-in link
every 5 s, and waits up to 15 minutes. With the policy saved, open the link in a browser,
logged in to Tailscale as the login in `tagOwners`, and choose Connect:

![Tailscale's Connect device page for the device unreel](../images/setup/tailscale-sign-in.png)

**It worked when** the command ends with the device's address:

```console
$ unreel setup --tailscale --funnel
disk: 2 to download, 27.8 MB, and 118.7 GB free
...
bin/unreel-funnel: downloading 27.7 MB from https://github.com/BenEpstein/unreel/releases/download/tools-1/unreel-funnel
bin/unreel-funnel.LICENSE: downloading 0.1 MB from https://github.com/BenEpstein/unreel/releases/download/tools-1/unreel-funnel.LICENSE
ready. tools: /Users/you/.local/share/unreel  library: /Users/you/.local/share/unreel/library  command: /Users/you/.local/bin/unreel
{"recheck": {...}}
funnel: the tailnet policy, at https://login.tailscale.com/admin/acls/file, needs these merged into what it has:
  "tagOwners": {"tag:unreel": ["you@example.com"]}
  "nodeAttrs": [{"target": ["tag:unreel"], "attr": ["funnel"]}]
  "tests": [{"src": "tag:unreel", "deny": ["you@example.com:22", "you@example.com:443", "you@example.com:8443"]}]
  in "acls" and "grants", each "src": ["*"] made "src": ["autogroup:member"] and your own tags but tag:unreel, such as tag:server, so tag:unreel reaches no device
funnel: save the policy with these lines first, then open the link the node unreel prints, as you@example.com: Tailscale refuses tag:unreel until the policy has it
2026/12/04 21:00:00 To start this tsnet server, restart with TS_AUTHKEY set, or go to: https://login.tailscale.com/a/...
door: on at https://<your-mac>.<your-tailnet>.ts.net:8443/mcp
funnel: on, letting in 160.79.104.0/21 153.61.208.0/20
funnel: at https://unreel.<your-tailnet>.ts.net/mcp
```

At [Machines](https://login.tailscale.com/admin/machines), Tailscale lists
the device as `unreel`, with `tag:unreel` and Funnel:

![Tailscale's Machines page, the device unreel with tag:unreel and Funnel](../images/setup/tailscale-node.png)

Copy the last address. `unreel status` shows it running, at
`funnel.address`:

```console
$ unreel status
{
 ...
 "funnel": {
  "address": "https://unreel.<your-tailnet>.ts.net/mcp",
  "launch_agent": "loaded",
  "running": true,
  "from": "160.79.104.0/21 153.61.208.0/20",
  "open_to_all": false,
  "built": true
 },
 "cloud_clients": [],
 ...
}
```

`setup` checks that the device is named `unreel`, carries `tag:unreel` and
may use Funnel on 443. If not, it stops with the fix, before it turns
anything on. An old device named `unreel` holds the name, so
Tailscale names the new one `unreel-1`, and `setup` stops with
`the tailnet named this node unreel-1..., so another device holds unreel:
remove it at https://login.tailscale.com/admin/machines`. Remove the old
`unreel` at [Machines](https://login.tailscale.com/admin/machines), then run
`unreel setup --tailscale --no-funnel` and `--funnel` again.

## 3. Make a token for claude.ai

```text
unreel token claude-ai
```

It prints the token once, as one line of JSON:

```console
$ unreel token claude-ai
{"client": "claude-ai", "x-api-key": "<the token>"}
```

Copy the token now. unreel keeps only its hash, so it can never show it
again. A token is the whole key: whoever holds it reads every record and
uses every MCP tool but `settings_set`, `stop` too, from anywhere, until it
is cancelled. Keep it like a password. Give each client its own, and cancel
one you no longer use.

## 4. Add the connector in claude.ai

1. In claude.ai, open Plugins in the sidebar, then Add, then Add custom
   connector:

   ![claude.ai's Plugins page, the Add menu open](../images/setup/claude-ai-add.png)

2. Paste the `unreel` device's address from step 2 as the Server URL, then
   Continue.
3. Name it `unreel`. Sign-in method starts on OAuth, with `The server
   returned HTTP 403`: that is unreel refusing OAuth. Choose API key, paste
   the token as the key, and set Send as to `x-api-key`. Add no extra
   header: the key is the only one it needs.

   ![claude.ai's Add custom connector, API key sent as x-api-key](../images/setup/claude-ai-connector.png)

4. Add.

Once added, its page shows it Connected, with unreel's MCP tools:

![The unreel connector in claude.ai, Connected, its tools listed](../images/setup/claude-ai-connected.png)

A connector's sign-in method cannot change once added. One added with
OAuth never works: remove it and add it again with an API key. The Free plan
has one custom connector.

Claude Desktop lists the same connector, with nothing to set up on its side:
in the message box, click +, then Plugins, then Connectors, as
[Claude Desktop](this-mac.md#claude-desktop) shows. A call from Claude
Desktop or the Claude phone apps is untried.

**It worked when** a new chat, with the unreel connector on, passes this:

```text
Use unreel's status tool and tell me what it says.
```

The answer is the same `status` as on the Mac: `funnel` running, and
`cloud_clients` naming `claude-ai`.

## Claude Code on the web

Use the claude.ai connector, or put the server in your repo's `.mcp.json`:

```json
{
  "mcpServers": {
    "unreel": {
      "type": "http",
      "url": "https://unreel.<your-tailnet>.ts.net/mcp",
      "headers": {"x-api-key": "${UNREEL_TOKEN}"}
    }
  }
}
```

In the cloud environment, set the variable `UNREEL_TOKEN` to a token of
its own, from `unreel token claude-code-web`, and allow network access to
`*.ts.net`. Its calls may come from outside `funnel_from`:
`~/.local/share/unreel/funnel.log` on the Mac counts the refusals. Untried.

## When it does not connect

- **`requested tags [tag:unreel] are invalid`:** the sign-in link was opened
  before the policy was saved. Save step 1's lines, then run
  `unreel setup --tailscale --funnel` again and open its new link.
- **`Error 502: Bad gateway`, in the first minute after the device signs
  in:** the new device fetches its certificate on the first call it lets in.
  Wait a minute and try again.
- **The connector says it cannot connect:** `unreel status` on the Mac shows
  whether the `funnel` is `running`. If it is not, run
  `unreel setup --tailscale --funnel` again: it says what stopped it.
- **Refused, 403:** the token is wrong or cancelled, or the connector signs
  in with OAuth. Make a new token, then remove the connector and add it again
  with an API key sent as `x-api-key`.
- On the Mac, `unreel log --via door` shows each call and refusal, the
  connector's calls as `funnel:claude-ai`. A call the `unreel` device
  refused never reached the Mac's log: `~/.local/share/unreel/funnel.log`
  counts those.

## Undo

1. Cancel the token. The next call with it is refused:

   ```console
   $ unreel token claude-ai --cancel
   {"client": "claude-ai", "cancelled": true}
   ```

2. Turn the `unreel` device off. This stops it, signs it out and deletes
   its keys. Your own devices still reach unreel:

   ```text
   unreel setup --no-funnel
   ```

   **It worked when** it prints `funnel: off`, then runs `setup` as usual:

   ```console
   $ unreel setup --no-funnel
   funnel: off
   funnel: Tailscale keeps a signed out device, and its name: if https://login.tailscale.com/admin/machines lists unreel or unreel-<n>, remove it
   disk: 0 to download, 0.0 MB, and 118.7 GB free
   ...
   ready. tools: /Users/you/.local/share/unreel  library: /Users/you/.local/share/unreel/library  command: /Users/you/.local/bin/unreel
   {"recheck": {...}}
   ```

   Tailscale keeps the old `unreel` device in
   [Machines](https://login.tailscale.com/admin/machines). To turn it
   on again, remove that device there first, then run
   `unreel setup --tailscale --funnel`. Left there, it holds the name, and
   `setup` stops as step 2 says.

3. Remove the connector in claude.ai, and the policy lines of step 1 if
   nothing else uses `tag:unreel`.
