<p align="center">
  <img src="docs/images/logo.svg" width="88" alt="unreel">
</p>

<h1 align="center">unreel</h1>

<p align="center"><b>Your agent can finally watch videos.</b></p>

<p align="center">
  The reels, posts and talks you save, in English or Hebrew, as words said,
  text on screen and pictures. Free and private, on your Mac.
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#use-it-with-your-agent">Use it with your agent</a> ·
  <a href="docs/usage.md">Use it</a> ·
  <a href="docs/how-it-works.md">How it works</a>
</p>

![A NASA video about the supermoon on the left. On the right, its record: the lines said with their times, the text on screen, and the pictures kept](docs/images/hero.png)

## What you get

- **Words and screen.** What is said and what is shown, slides, captions and
  charts, each with its time. The screen often spells the name the speech
  gets wrong.
- **Pictures** where the screen changed, small, kept with the record.
- **YouTube, TikTok, X and Instagram**, logged out, and your own video,
  audio, image and PDF files.
- **English and Hebrew**, speech and screen text. Hebrew once you run
  `unreel setup --with-hebrew`.
- **Local and free.** The models run on your Mac. No account, no API key,
  nothing left running. Video and audio are deleted once the record is
  written.
- **A cache, not an archive.** A record not read for 30 days is forgotten,
  or never if you set `keep_days` to `forever`.

It does not summarise, judge or describe pictures: your agent does that.

## Install

You need a Mac with Apple silicon, 16 GB of memory and 30 GB of free disk.
One line installs everything:

```text
curl -fsSL https://raw.githubusercontent.com/BenEpstein/unreel/main/install.sh | bash
# Hebrew too: ... | bash -s -- --with-hebrew
```

With Hebrew, read [Surya's licence](docs/licences.md#surya) first.
[Set up unreel on your Mac](docs/setup/mac.md) shows each step and what it
downloads.

Then read a video, NASA JPL's skywatching tips for November, the one in the
picture above:

```text
unreel 'https://www.youtube.com/watch?v=PN-iD6VTmyc'        # read it. Send again to see it running, then done
unreel show 'https://www.youtube.com/watch?v=PN-iD6VTmyc'   # its record: words, screen text, pictures
```

## Use it with your agent

unreel comes as a plugin for your agent: an MCP server and the `watch`
skill, to read a video or post and answer a question about it with times.

| Your agent runs | Guide |
|---|---|
| on this Mac: Claude Code, Claude Desktop, Codex, Cursor, Antigravity, Grok Build | [Use it from this Mac](docs/setup/this-mac.md) |
| on your laptop or another device of yours, or a Grok Bot | [Use it from your other devices](docs/setup/other-device.md), over Tailscale |
| in claude.ai, the Claude apps or Claude Code on the web | [Use it from claude.ai and the Claude apps](docs/setup/cloud.md), over Tailscale |

Or paste [one prompt](docs/setup/README.md#let-your-agent-set-it-up) and
let your agent set it all up.

## More

- [Use unreel](docs/usage.md): your first video, and how to choose a model.
- [How it works](docs/how-it-works.md): what it reads, what runs, what leaves your Mac and what it keeps.
- [Uninstall](docs/setup/uninstall.md), and the [licences](docs/licences.md) of what `setup` downloads.
- [Contributing](CONTRIBUTING.md) and the [glossary](GLOSSARY.md).

## Licence

MIT, in [LICENSE](LICENSE). The tools and models `setup` downloads have their
own licences, in [docs/licences.md](docs/licences.md).
