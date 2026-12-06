# Uninstall

This removes unreel from your Mac and your agents. Your records stay unless
you ask, so a reinstall finds them.

## 1. Remove it from your agents

Each guide's Undo says how, per agent:

- on this Mac: [Use it from this Mac](this-mac.md), for example
  `/plugin uninstall unreel@unreel` in Claude Code.
- on your other devices: [Use it from your other devices](other-device.md#undo).
- in claude.ai: remove the unreel connector, as
  [Use it from claude.ai and the Claude apps](cloud.md#undo) says.

## 2. Cancel the cloud tokens

`unreel status` lists the `cloud_clients` that have a token. Cancel each:

```console
$ unreel status
{
 ...
 "cloud_clients": [
  "claude-ai"
 ],
 ...
}
$ unreel token claude-ai --cancel
{"client": "claude-ai", "cancelled": true}
```

Skip this if the list is empty.

## 3. Remove what unreel made

```text
unreel uninstall
```

It turns off what your other devices and claude.ai reach, then removes the
tools, the models and the settings. It is refused while a job runs, and safe
to run twice. **It worked when** it keeps your library and names the last step:

```console
$ unreel uninstall
door: off
funnel: off
library: kept at /Users/you/.local/share/unreel/library, 12.3 MB
a reinstall reads it
then: uv tool uninstall unreel
```

A reinstall finds the library at its default place,
`~/.local/share/unreel/library`, and reads it. A library you moved elsewhere
needs its `library` setting again. `unreel uninstall --with-library`
deletes your records too. There is no undo for that.

## 4. Remove the command

```text
uv tool uninstall unreel
```

**It worked when** `command -v unreel` prints nothing:

```console
$ uv tool uninstall unreel
Uninstalled 1 executable: unreel
$ command -v unreel
$
```

## 5. Tidy up, if you like

- The tailnet policy lines for `tag:unreel`, if you added them for
  [claude.ai](cloud.md) and nothing else uses the tag.
- The old `unreel` device, which Tailscale keeps in
  [Machines](https://login.tailscale.com/admin/machines) after it is off.
- uv: other programs may use it, so unreel leaves it, even one install.sh
  added. [uv's own steps](https://docs.astral.sh/uv/getting-started/installation/#uninstallation)
  remove it.
