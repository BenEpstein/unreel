# How unreel works

## What it reads

- YouTube and TikTok videos, X videos and posts, Instagram reels and posts,
  logged out. A post that needs a login is not read.
- Your own files, or a link straight to one: JPEG, PNG and WebP images,
  PDFs up to 300 pages, and audio and video in
  [the formats unreel's ffmpeg opens](licences.md#ffmpeg), such as MP4, MOV,
  MP3 and WAV.
- English speech and screen text. Hebrew too, after `setup --with-hebrew`.

One video or post per link: not a playlist, a channel, a live stream,
Reddit, LinkedIn or a page a post links to. Up to 12 hours and 2 GB a
source, by default. No handwriting, and it does not say who speaks. Other
sites [yt-dlp](https://github.com/yt-dlp/yt-dlp) reads, and other languages,
may work, untested.

## What runs on your Mac

unreel is a command, not a service. A job's tools and models end with it,
even when it fails. A killed worker's tool ends at the next job or
`unreel stop`. One job at a time on the whole Mac: the others wait their
turn. Nothing is scheduled. Only what you turn on stays
on: the door for [your other devices](setup/other-device.md) and the Funnel
node for [claude.ai](setup/cloud.md).

## What leaves your Mac

No telemetry, no account. Only while a command needs them, unreel reaches:

- the link's site and the hosts it leads to, logged out. Instagram only
  from an Instagram link, at most once every 15 s by default.
- huggingface.co, GitHub and Python's package servers, for pinned tools,
  models and packages.
- Tailscale, while the door or the Funnel node is on.

Each sees your Mac's IP address. An agent that reads a record sends it to
its own model's provider.

## What it keeps

Everything is in `~/.local/share/unreel`, the settings in `~/.config/unreel`,
one folder per record. Video and audio are deleted once the record is
written; a failed read can keep them in the scratch folder, to resume.
TikTok's page cookie lives one job. The audit log keeps one line per command,
with the link or file it read, never a token. The library is a cache: a
record not read for `keep_days`, 30 days by default, keeps only its history.
Back up `~/.config/unreel`, and the library if `keep_days` is `forever`:
`setup` brings back the rest.

## Limits, no sandbox

A stranger's link or file is held by limits: every tool runs under a memory
and a time limit, downloads are capped, ffmpeg opens only the formats above,
no tool gets a shell, and a link reaches only public addresses. The door lets
in only your own login, or a cloud client's token.

Still open: a bug inside ffmpeg, words in a record that try to instruct an
agent, any program on the Mac calling the door as you, and a token until you
cancel it.

## Each site's terms

For your own saves: each site's terms are yours to follow. unreel hosts and
shares nothing, and is not affiliated with any site. Not legal advice. When
a site that worked starts to fail, run `unreel update`.
