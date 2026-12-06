# Set up unreel on your Mac

This puts the `unreel` command on your Mac and downloads its models. Every
other guide starts here.

Each step shows what to run, then what you see when it worked. Your numbers,
versions and user name differ. Long output is cut short with `...`.

**You need:** a Mac with Apple silicon, 16 GB of memory and 30 GB of free disk.

## 1. Check the Mac

```text
uname -m
echo "$(( $(sysctl -n hw.memsize) / 1073741824 )) GB"
df -h ~ | tail -1 | awk '{print $4}'
```

**It worked when** it prints `arm64`, then `16 GB` or more, then `30Gi` or
more free:

```console
$ uname -m
arm64
$ echo "$(( $(sysctl -n hw.memsize) / 1073741824 )) GB"
16 GB
$ df -h ~ | tail -1 | awk '{print $4}'
120Gi
```

## 2. Install unreel

```text
curl -fsSL https://raw.githubusercontent.com/BenEpstein/unreel/main/install.sh | bash
# Hebrew too: ... | bash -s -- --with-hebrew
```

It checks the Mac and its free disk, installs [uv](https://docs.astral.sh/uv/)
into `~/.local/bin` if it is missing, then the newest release of unreel as
`~/.local/bin/unreel`, adds that folder to your shell's PATH with
`uv tool update-shell`, then runs `unreel setup`. `setup` downloads unreel's
own ffmpeg and ffprobe, `whisper-cli` and the OCR tool from unreel's tools
release on GitHub, and 1.6 GB of models from Hugging Face, each checked
against a pinned hash. It compiles nothing.

It writes only into your home and uv's folders: no sudo, no Homebrew, no
Xcode. It refuses, naming why, on anything but a Mac with Apple silicon or
without the free space it needs.

**It worked when** it ends with `ready.`:

```console
$ curl -fsSL https://raw.githubusercontent.com/BenEpstein/unreel/main/install.sh | bash
disk: 2200 MB needed, 123289 MB free
uv: installing from https://astral.sh/uv/0.13.10/install.sh
...
unreel: installing https://github.com/BenEpstein/unreel/releases/download/.../unreel-...-py3-none-any.whl
...
Installed 1 executable: unreel
Created configuration file: /Users/you/.zshenv
Restart your shell to apply changes
disk: 9 to download, 1.7 GB, and 120.4 GB free
skipped, Hebrew is off: llama-server, the Hebrew speech model, the Hebrew screen model. `/Users/you/.local/bin/unreel setup --with-hebrew` adds them
ffmpeg: downloading 8.6 MB from https://github.com/BenEpstein/unreel/releases/download/tools-1/ffmpeg
ffprobe: downloading 8.5 MB from https://github.com/BenEpstein/unreel/releases/download/tools-1/ffprobe
whisper-cli: downloading 8.2 MB from https://github.com/BenEpstein/unreel/releases/download/tools-1/whisper-cli
unreel-ocr: downloading 0.1 MB from https://github.com/BenEpstein/unreel/releases/download/tools-1/unreel-ocr
COPYING.LGPLv2.1: downloading 0.0 MB from https://github.com/BenEpstein/unreel/releases/download/tools-1/COPYING.LGPLv2.1
COPYING.dav1d: downloading 0.0 MB from https://github.com/BenEpstein/unreel/releases/download/tools-1/COPYING.dav1d
whisper-cli.LICENSE: downloading 0.0 MB from https://github.com/BenEpstein/unreel/releases/download/tools-1/whisper-cli.LICENSE
ggml-large-v3-turbo.bin: downloading 1.6 GB from https://huggingface.co/ggerganov/whisper.cpp/resolve/...
ggml-silero-v5.1.2.bin: downloading 0.9 MB from https://huggingface.co/ggml-org/whisper-vad/resolve/...
ready. tools: /Users/you/.local/share/unreel  library: /Users/you/.local/share/unreel/library  command: /Users/you/.local/bin/unreel
{"recheck": {"checked": 0, "busy": 0, "repaired": 0, "suspect": 0, "changed": 0, "rules": {}}}
Open a new terminal, and `unreel` works there.
```

Apps and agents start unreel without your shell's PATH, so their setup in
[this-mac.md](this-mac.md) names the full path, `~/.local/bin/unreel`.

In a new terminal, `unreel status` shows nothing `missing`:

```console
$ unreel status
{
 "worker": "idle",
 "job": null,
 ...
 "door": "off",
 "funnel": "off",
 "cloud_clients": [],
 "hebrew": "off: run `/Users/you/.local/bin/unreel setup --with-hebrew` to read Hebrew",
 "missing": [],
 ...
}
```

Running the line or `unreel setup` again is safe: it skips what is already there.

Hebrew is off by default. `unreel setup --with-hebrew` adds it: 3 GB more,
with Surya, whose licence binds whoever downloads it. Read
[Surya](../licences.md#surya) first.

The models are the measured defaults. To try another, see
[Choose a model](../usage.md#choose-a-model).

## 3. Read your first video

A public NASA video:

```text
unreel 'https://www.youtube.com/watch?v=PN-iD6VTmyc'
```

It waits up to 60 s, then prints the record's state as one line of JSON.
A longer job prints `"state": "running"` and goes on by itself: send the
same line again to see where it is. **It worked when** it prints
`"state": "done"`:

```console
$ unreel 'https://www.youtube.com/watch?v=PN-iD6VTmyc'
{"id": "01964725be4d859e", "state": "running", "stage": "words", ...}
$ unreel 'https://www.youtube.com/watch?v=PN-iD6VTmyc'
{"id": "01964725be4d859e", "state": "done", "stage": "record", "error": null, ...}
```

Then read the record:

```console
$ unreel show 01964725be4d859e
{
 ...
 "metadata": {"title": "What's Up: November 2026 Skywatching Tips from NASA", ...},
 "transcript": [...],
 ...
}
```

The record is a folder in `~/.local/share/unreel/library`.

## Next

- An agent on this Mac: [Use it from this Mac](this-mac.md).
- Your other devices: [Use it from your other devices](other-device.md).
- claude.ai and the Claude apps: [Use it from claude.ai and the Claude apps](cloud.md).
- To update: `unreel update`.

## Undo

[Uninstall](uninstall.md) removes the tools, the models and the command. It
keeps your records unless you ask.
