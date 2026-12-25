# Licences

unreel's own code is under the MIT licence, in [LICENSE](../LICENSE). It
ships no model. `unreel setup` downloads the tools, unreel's own ffmpeg and
ffprobe among them, and the models onto your Mac, each from its own home, and
each comes under its own licence. This page lists them. It is a summary, not
legal advice. The licence each row
links is the one that holds.

## What `setup` downloads

Each file is pinned to one release or commit and checked against its
SHA-256. A file whose hash differs stops `setup`.

| File | Size | From | Licence |
|---|---|---|---|
| Whisper large v3 turbo, `ggml-large-v3-turbo.bin` | 1.6 GB | [ggerganov/whisper.cpp](https://huggingface.co/ggerganov/whisper.cpp/tree/5359861c739e955e79d9a303bcbc70fb988958b1) on Hugging Face | MIT, as OpenAI's [whisper-large-v3-turbo](https://huggingface.co/openai/whisper-large-v3-turbo) |
| Silero speech detector v5.1.2, `ggml-silero-v5.1.2.bin` | 0.9 MB | [ggml-org/whisper-vad](https://huggingface.co/ggml-org/whisper-vad/tree/9ffd54a1e1ee413ddf265af9913beaf518d1639b) | MIT, as [Silero VAD](https://github.com/snakers4/silero-vad) |

With `setup --with-hebrew`, also:

| File | Size | From | Licence |
|---|---|---|---|
| ivrit-ai Whisper large v3 turbo, `ggml-model.bin` | 1.6 GB | [ivrit-ai/whisper-large-v3-turbo-ggml](https://huggingface.co/ivrit-ai/whisper-large-v3-turbo-ggml/tree/2130c78e4a9cb4914cc4df91a1c3031407789705) | Apache 2.0: see [ivrit-ai](#ivrit-ai) |
| Surya 2.5, `surya-2.5.gguf` | 1.2 GB | [datalab-to/surya-ocr-2.5-gguf](https://huggingface.co/datalab-to/surya-ocr-2.5-gguf/tree/eb78671ae9af9bdddfac2e25507c55337b6098e2) | modified OpenRAIL-M: see [Surya](#surya) |
| Surya 2.5 image reader, `surya-2.5-mmproj.gguf` | 0.2 GB | the same | the same |

The SHA-256 of each is in
[src/unreel/model/pins.py](../src/unreel/model/pins.py). A speech model you
choose with `setup --speech-model` comes under its own licence: read it on
its Hugging Face page.

## The tools `setup` downloads

Each is one file, checked against its SHA-256 in
[src/unreel/setup.py](../src/unreel/setup.py). `setup` compiles nothing.
unreel's tools release is built by
[scripts/build_tools.py](../scripts/build_tools.py), and puts a `.LICENSE`
file beside `whisper-cli` and `unreel-funnel` with the notices of the code
built into each, and `COPYING.LGPLv2.1` and `COPYING.dav1d` beside `ffmpeg`
and `ffprobe`. `setup` downloads each of these beside its tool.

| Tool | From | Licence |
|---|---|---|
| `ffmpeg` and `ffprobe` | unreel's tools release [`tools-1`](https://github.com/BenEpstein/unreel/releases/tag/tools-1), built from FFmpeg 9.0.3 and dav1d 1.5.5 | LGPL 2.1 or later, with dav1d's BSD 2-clause: see [FFmpeg](#ffmpeg) |
| `whisper-cli` | unreel's tools release, built from [whisper.cpp](https://github.com/ggml-org/whisper.cpp) at commit `5eaee0cc9024eb9e9a99469199920c8b7f5cb9ec` | MIT |
| the Vision OCR tool | unreel's tools release, built from [src/unreel/model/ocr.swift](../src/unreel/model/ocr.swift) in this repo, on macOS's own Vision framework | MIT |
| `unreel-funnel`, only with `--funnel` | unreel's tools release, built with Go 1.27.4 from [src/unreel/funnel_go/](../src/unreel/funnel_go/) in this repo, on [tailscale.com](https://github.com/tailscale/tailscale) v1.106.3 and the modules in [go.sum](../src/unreel/funnel_go/go.sum) | MIT, with Go's and each module's own notices, tailscale.com's BSD 3-Clause among them, in `unreel-funnel.LICENSE` |
| `llama-server`, only with `--with-hebrew` or a `--screen-model` that names a Surya model | [llama.cpp](https://github.com/ggml-org/llama.cpp)'s own release `b12662` for macOS arm64, its `LICENSE` inside | MIT |

## What installs with unreel

uv installs these Python packages with unreel, each with its own
dependencies, from PyPI with its licence files in its `.dist-info` folder.
unreel copies none of them. `uv tree` lists all of them.

| Package | Licence |
|---|---|
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | Unlicense |
| [surya-ocr](https://github.com/datalab-to/surya) | Apache 2.0, the code. The weights are the model above |
| Pillow | MIT-CMU, with the image libraries it bundles under their own licences |
| Beautiful Soup | MIT |
| curl_cffi | MIT, with curl-impersonate (curl and BoringSSL) built in, under their own licences |
| mcp, pydantic, AnyIO | MIT |
| Starlette, Uvicorn | BSD 3-Clause |

Among their dependencies, these ask more than a notice:

| Package | Comes with | Licence |
|---|---|---|
| mutagen | yt-dlp | GPL 2.0 or later. yt-dlp uses it only to embed a thumbnail, which unreel never asks for |
| certifi | yt-dlp | MPL 2.0 |
| tqdm | surya-ocr | MPL 2.0 and MIT |
| pypdfium2 | unreel and surya-ocr | BSD 3-Clause and Apache 2.0, with PDFium and its libraries under their own licences |

## FFmpeg

`ffmpeg` and `ffprobe` are [FFmpeg](https://ffmpeg.org) 9.0.3 with
[dav1d](https://code.videolan.org/videolan/dav1d) 1.5.5 inside to decode AV1,
built by [scripts/build_tools.py](../scripts/build_tools.py) with only what
unreel uses. FFmpeg's part is under the GNU Lesser General Public License,
version 2.1 or later: its configure turns on no GPL part and no nonfree part.
dav1d's is under its BSD 2-clause licence, below. `ffmpeg -L` prints
FFmpeg's licence notice and `ffmpeg -version` its configure line.

- **FFmpeg's source:** [ffmpeg-9.0.3.tar.xz](https://ffmpeg.org/releases/ffmpeg-9.0.3.tar.xz),
  SHA-256 `ca9648b3add91f598ae8fecdddc18d8e58adc210efff22fd14a3ed39664aa7da`,
  signed by FFmpeg's release key `FCF986EA15E6E293A5644F10B4322F04D67658D8`.
- **dav1d's source:** [dav1d-1.5.5.tar.xz](https://downloads.videolan.org/pub/videolan/dav1d/1.5.5/dav1d-1.5.5.tar.xz),
  SHA-256 `ca96b1d0ba3f01f55de7231d775892b64994ba061aaeeaaa4f662a390b3abf9e`,
  signed by the VideoLAN release key `65F7C6B4206BD057A7EB73787180713BE58D1ADC`.
- **dav1d is built with:**

  ```text
  meson setup build --prefix=<dav1d>/installed --default-library=static -Denable_tools=false -Denable_tests=false -Dc_args=-mmacosx-version-min=13.3
  ```

  then its `build/config.h` sets `HAVE_I8MM`, `HAVE_SVE` and `HAVE_SVE2` to
  0, since the M1 has none of them, and `ninja -C build install`. unreel
  changes no source file of either.
- **FFmpeg's configure line,** as `ffmpeg -version` prints it:

  ```text
  ./configure --disable-everything --disable-autodetect --disable-network --disable-avdevice --disable-doc --disable-i8mm --disable-sve --pkg-config-flags=--static --enable-zlib --enable-libdav1d --enable-protocol=file --enable-demuxer='mov,matroska,ogg,mp3,wav,aiff,flac,aac,mpegts,image2,image_jpeg_pipe,image_png_pipe,image_webp_pipe' --enable-decoder='h264,hevc,vp8,vp9,libdav1d,mpeg4,h263,prores,mjpeg,png,webp,aac,alac,ac3,eac3,mp2float,mp3float,opus,vorbis,flac,amrnb,amrwb,adpcm_ima_wav,adpcm_ms,pcm_s16le,pcm_s16be,pcm_s24le,pcm_s24be,pcm_s32le,pcm_s32be,pcm_f32le,pcm_f32be,pcm_f64le,pcm_f64be,pcm_u8,pcm_s8,pcm_alaw,pcm_mulaw' --enable-parser='h264,hevc,vp8,vp9,av1,mpeg4video,h263,mjpeg,png,webp,aac,ac3,opus,mpegaudio,vorbis,flac,amr' --enable-filter='select,settb,scale,aresample' --enable-encoder='pcm_s16le,mjpeg' --enable-muxer='wav,image2' --extra-cflags='-mmacosx-version-min=13.3' --extra-ldflags='-mmacosx-version-min=13.3 -Wl,-dead_strip_dylibs'
  ```

- **What it holds:** the readers of the kinds unreel opens, the decoders of
  H.264, HEVC, VP8, VP9, AV1, MPEG-4 Part 2, H.263, ProRes, AAC, ALAC, AC-3,
  E-AC-3, MP2, MP3, Opus, Vorbis, FLAC, AMR, ADPCM, PCM, A-law, mu-law, JPEG,
  PNG and WebP, and WAV and JPEG out. No network, no device, no hardware decoder, and
  only macOS's own zlib outside FFmpeg and dav1d.

### What the LGPL asks

unreel runs `ffmpeg` and `ffprobe` as programs of their own and links none of
their code, so unreel's own code stays MIT. Whoever passes on FFmpeg's files
owes what the LGPL 2.1 asks of anyone who shares the library in object form:

- **The notice and the licence.** This page says the files are FFmpeg under
  the LGPL 2.1, and `ffmpeg -L` prints that notice. `COPYING.LGPLv2.1`, the
  licence itself from the same source, sits beside the files in the release
  and in `bin/` of the tools folder.
- **The source, from the same place.** The release that holds the files also
  holds the exact `ffmpeg-9.0.3.tar.xz` and `dav1d-1.5.5.tar.xz` they were
  built from, and this page and `scripts/build_tools.py` say how. Their own
  links are above.
- **Your rights stay yours.** You may change FFmpeg, build it again and put
  your build in `bin/` of the tools folder. unreel adds no term to the LGPL.

This software uses code of FFmpeg licensed under the LGPLv2.1, and its
source can be downloaded from the release that holds it or from
[ffmpeg.org](https://ffmpeg.org/releases/ffmpeg-9.0.3.tar.xz).

### dav1d's licence

dav1d's BSD 2-clause licence asks that its notice come with the files, as
here and as `COPYING.dav1d` beside them, in the release and in `bin/` of the
tools folder:

```text
Copyright © 2018-2025, VideoLAN and dav1d authors
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND
ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

### When FFmpeg or dav1d ships a security release

1. `FFMPEG_SOURCE` and `FFMPEG_SOURCE_SHA256`, or `DAV1D_SOURCE` and
   `DAV1D_SOURCE_SHA256`, in `scripts/build_tools.py` move to the new
   release, its signature checked first.
2. CI builds the tools again and uploads them, with that source and its
   licence, to a new release, `tools-2` and on. `TOOLS_RELEASE` in
   `src/unreel/setup.py` moves to it, and with it the hash and size of every
   file `setup` takes from it, as CI printed them: `whisper-cli`, the OCR
   tool, the Funnel node and the licences too, not only `ffmpeg` and
   `ffprobe`, since each release is built whole.
3. A new release of unreel carries the new pins. `unreel update` installs it
   and runs `setup`, which finds the files' hashes changed and downloads the
   new `ffmpeg` and `ffprobe`.

## ivrit-ai

The Hebrew speech model is ivrit-ai's Whisper large v3 turbo, in the format
whisper.cpp reads. Its
[model card, at the commit setup pins](https://huggingface.co/ivrit-ai/whisper-large-v3-turbo-ggml/blob/2130c78e4a9cb4914cc4df91a1c3031407789705/README.md),
names Apache 2.0, and so does the
[model it converts](https://huggingface.co/ivrit-ai/whisper-large-v3-turbo),
which ivrit-ai trained from OpenAI's Whisper large v3 turbo (MIT).

## Surya

Surya reads Hebrew screen text, and English screen text when `screen_model`
names it. Its code, the `surya-ocr` package, is Apache
2.0. Its weights are under Datalab's
[modified OpenRAIL-M licence](https://huggingface.co/datalab-to/surya-ocr-2.5-gguf/blob/eb78671ae9af9bdddfac2e25507c55337b6098e2/LICENSE),
and downloading them is agreeing to it. Its limits count you, your employer
and any entity you are affiliated with:

- **Personal use and research** are allowed, unless the competitor limit
  below applies.
- **Any other use** is not allowed when you, your employer or an entity you
  are affiliated with made more than 5M USD in gross revenue last year, or
  has raised more than 5M USD in equity or debt. Datalab sells a licence for
  that.
- **Competitors.** When you, your employer or an entity you are affiliated
  with offers any product or service that competes with Datalab's, you may
  not use it at all, for personal use or research either.
- **The screen text is covered.** The licence reaches what the model writes:
  the screen lines Surya read, those whose `ocr` is `surya-2.5`, and in
  `show` those with no `ocr` of their own when the record's is. Wherever you use
  that text, credit Datalab, link the model and give a copy of the licence.
  The text, and what you make from it, stays under this licence.
- **Sharing the model files** passes the licence and its limits on.

The licence does not define research or an affiliated entity. It holds, not
this summary: read it before you use Hebrew screen text at work.

Only `setup --with-hebrew`, or a `setup --screen-model` that names a Surya
model, fetches Surya. Without either, nothing under this licence is on your
Mac.
