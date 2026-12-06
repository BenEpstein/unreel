# unreel verification map

The maintained source for verifying what an unreel user sees. Read this index, then use the feature file as the recipe. [SKILL.md](../SKILL.md) holds the launch, doctor, proof and cleanup steps; `verify.py --help` lists the helper's commands.

## Baseline preconditions

- SKILL.md steps 1 to 3 are done: `doctor` passed and `init` opened a run.

## Driving conventions

- Every `unreel` command goes through `verify.py unreel <journey> <label> -- <args>`. The journey name is the feature file's name without `.md`.
- Every link and path in single quotes, as a bot writes it.
- Read the record's `id` from the printed JSON and pass it to `verify.py check`.
- `--wait` long enough for the journey, so one read ends with `done` or `failed`. A read that prints `running` is polled by the same read again, which then shows the exit code of the end state.
- A later read of the same link or file may leave out `--lang`: the record keeps the language of its first request.
- Run the Instagram journeys in the order the files give: the control reel first, then the dead reel. Together they take the run's 3 Instagram page requests. [get-post](./get-post.md) takes 2 in a run of its own, and its carousel with a video one more in a third run.
- Run [read-library](./read-library.md) right after get-link, get-file and get-failure up to its list, before any other journey: its counts are of those records. get-failure's last step comes after it, then [settings](./settings.md) and [log](./log.md), whose lines are of those steps.
- Run [mcp](./mcp.md) and [door](./door.md) in a run where get-file and get-link did not run, such as get-post's: they read `en-video` and the YouTube video with `lang` `en`, and a record read first with no language refuses another. Run [hebrew-screen](./hebrew-screen.md) last: its last steps make Surya fail, then turn Hebrew off, for the rest of the run. [keep-days](./keep-days.md), [stop](./stop.md) and [switch-model](./switch-model.md) each read `en-video` first, so each runs in a run of its own; switch-model also leaves the screen on Surya between its steps and ends with a low screen memory limit and Hebrew off.
- A YouTube step that ends `blocked`, with `rate-limited by YouTube`, `captcha`, `not a bot` or `youtube.com blocked this Mac` in `error.detail`, is YouTube blocking the Mac, not an unreel bug. unreel then leaves YouTube alone for `site_block_s` on the whole Mac. Report that step as skipped, finish the run, and try the journey again in a new run after the time the detail names.
- A step that ends `fetch_error` with `under 50 KB/s` in `error.detail` hit the download floor: the download brought under 50 KB/s for 120 s, and a `guard` event with `rule` `download_floor` is in the record log. That is the Mac's network or the site, not unreel. Run the same read once more, which retries it. A second one is a finding.
- `failed` is proved by exit code 1 from a read and `verify.py check --state failed --reason <reason>`. SKILL.md's Proof section holds the rest of the proof rules.

## Not here

The benchmark is repo tooling, not a `unreel` command: `hooks/benchmark.py`, whose runs the check uses for the model run and the English reel. It has no feature file.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behaviour. It then has exactly four H2 sections in this order: `Sub-features`, `How to get to it (user POV)`, `Driving it with verify.py`, `Gotchas`.

## Links the journeys name

Each but the last is public, needs no login, and points at no private account:

| Link | Why it is safe and stable |
|---|---|
| the control reel, from `verify.py control-reel` | unreel's own setting for telling a block from a dead reel, so it must load logged out. The map never writes it down |
| `https://x.com/nasa_sls/status/1005128647349624832` | A 60 s talk by a NASA scientist, posted in 2018 by a NASA account that NASA keeps as an archive |
| `https://www.youtube.com/watch?v=PN-iD6VTmyc` | "What's Up: November 2026", 215 s of skywatching tips with English captions, posted by NASA JPL's own channel |
| `https://www.youtube.com/shorts/FPJU3Ih8_B0` | A Short of the European Space Agency's own channel, with English captions, found on a public web page |
| `https://www.youtube.com/watch?v=aaaaaaaaaaa` | An id that names no video |
| `https://www.youtube.com/playlist?list=PLAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA`, `https://www.youtube.com/post/UgkxAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA` | Made up: unreel refuses them before any request, and the `list` of a video link is never read |
| `https://www.instagram.com/reel/AAAAAAAAAAA/` | A shortcode that names media id 0, which no post has |
| `https://www.tiktok.com/@nasa/video/7679483952507276558` | A 25 s video of NASA's own account, found by a web search: music, no speech, and a note on screen that starts "To the kids reading this" |
| `https://x.com/NWS_NTWC/status/2127267893574275172` | A text only post of the US National Tsunami Warning Center's own account, the `x-text` link of `hooks/links.py` |
| `https://x.com/NASA/status/2041557036274475228` | 4 Artemis II photos of the Moon, posted by NASA's own account in 2026, found on a public web page |
| `https://x.com/NASAAdmin/status/2106467844082770233` | A long post with a video, by the NASA Administrator's own account in 2026, found on a public web page that shows its text past 280 characters |
| `https://www.instagram.com/p/DcOX3hWFiey/` | An image post of NASA's own account, one photo of a nebula, the `instagram-image` link of `hooks/links.py` |
| `https://www.instagram.com/p/DUtJS9QEt0z/` | A carousel of NASA's own account, 3 launch photos, found on a public GitHub page that lists it as an example |
| `https://www.instagram.com/p/Dd7GZ70jYuM/` | A carousel of Louis Vuitton's own account: 3 photos and a video with sound and no words, item 2 |
| `https://x.com/NWS/status/2125280854251278457` | A post of the National Weather Service: a map and a forecast video with no words, item 2 |
| `https://assets.science.nasa.gov/content/dam/science/cds/svs/a010000/a014900/a014974/NASA_Pandora_SmallSat_Infographic.png` | NASA's Pandora mission infographic, a PNG of NASA's Scientific Visualization Studio (item 14974) with printed text. NASA images are not copyrighted under NASA's media usage guidelines |
| `https://astrobiology.nasa.gov/uploads/filer_public/4a/dd/4adda244-d5bb-4b8b-803a-f76b49a3174f/about_nasa_astrobiology_program-july15.pdf` | The NASA Astrobiology Program's own fact sheet, a 2 page PDF with its own text, on astrobiology.nasa.gov since 2015. NASA's works are not copyrighted under NASA's media usage guidelines |
| `https://example.com/` | A domain reserved for examples (RFC 2606) |
| `http://127.0.0.1/` | This Mac's own address: unreel refuses it before any connection |

## Features

- [Get a link](./get-link.md): an Instagram reel, an X post, a YouTube video, a Short and a TikTok video become `done` records, and every form of one YouTube video is its one record.
- [Get a post](./get-post.md): an Instagram image post and carousel, and an X text post, carousel and long post, become `done` records of their source type, with a picture per item, and a carousel's video is heard and read with its item.
- [Get an image](./get-image.md): a direct link to an image and an image file become `done` records of one item, its text read and one picture kept.
- [Get a PDF](./get-pdf.md): a direct link to a PDF with its own text and a scanned PDF file become `done` records, a page an item, the text layer read with no OCR and a scanned page by the OCR.
- [Get a media file](./get-file.md): a local video becomes a `done` record with known words and screen text.
- [Hebrew lecture](./hebrew-lecture.md): `--lang he` on whisper.cpp, killed mid job and resumed.
- [Hebrew screen text](./hebrew-screen.md): Hebrew lines from Surya, the English line kept, and with Hebrew off a reread that keeps the screen and a `--lang he` refused.
- [Links and files that cannot be read](./get-failure.md): a dead link, an unsupported site, a file of another kind and a link to this Mac fail with a failure reason, and a YouTube playlist or post is refused.
- [Read the library](./read-library.md): `list`, `show`, `log`, `status`, `stats` and `flag` on the records the run made.
- [The library is a cache](./keep-days.md): with `keep_days` `forever` the next job keeps a record read long ago, with `keep_days` 1 it forgets it and keeps its history, a read of its link reads it again, and `forget` forgets one now.
- [The MCP server](./mcp.md): an agent's `read`, `show`, `pictures`, `flag`, `list`, `flags`, `status` and `stats` through `unreel mcp`, a refusal as a tool error, and Claude Code reading a picture.
- [The door](./door.md): `unreel mcp --http` lets in the owner's login and, through Funnel, a cloud client's token to read a link, refuses a file, a settings change, another login, no login, and through Funnel no token, a wrong one or a cancelled one, and logs each.
- [The Funnel node](./funnel.md): claude.ai's connector reaches the live door through the node, a cloud client reads only its own actions, and a caller outside `funnel_from` is refused; a read from a claude.ai chat is the owner's step.
- [Settings](./settings.md): `settings` explains every setting, `settings set` saves one in bounds and refuses the rest, and the MCP tools do the same.
- [The logs](./log.md): `log` reads the audit log with its filters, and `--of` the library's, the door's and the Funnel node's.
- [Stop, and one job at a time](./stop.md): a second read waits its turn, `stop` and the MCP tool `stop` end the running and the waiting job as `stopped`, and the next read runs it again.
- [Switch a model](./switch-model.md): `setup --speech-model` downloads, pins and checks another Whisper model into the run's own tools folder, the next read names it, the same switch again does nothing, a model its role cannot use is refused, and `default` goes back. `--screen-model` puts Surya on an English screen, read after the words, each of its lines naming it, and `--hebrew-speech-model` switches the Whisper model of Hebrew speech.
- [Setup](./setup.md): `status` shows nothing missing; a fresh install is `fresh_mac.py`, and `setup` itself is the owner's step.
- [Uninstall](./uninstall.md): the refusal on scratch settings is held by the tests, and the live uninstall is the owner's step.

## Not mapped yet

Each needs its own feature file before a run can claim it. The proof is what the file must check. Each is left out for the reason given.

| Feature | Proof is | Left out because |
|---|---|---|
| A slide that builds | a video of 9 frames or more (over 16 s) whose card gains a line keeps the frame before the new line as a picture, even where it is not one of the frames spread in time to make 8, and `show` gives it its `from` and `to` | every map video with screen text is one still card, and a video of 8 frames or fewer keeps every frame, so the rule cannot show. It needs media of two cards over 9 frames or more |
| Hebrew found with no `--lang` | the first `whisper-cli` `tool` event has `ended_by_watch` true, then the Hebrew model runs, and `transcript.models` is the Hebrew model alone | hebrew-screen reads its video with `--lang he`, and the id is the file's bytes, so the same video cannot be read both ways in one run. The benchmark file `reel-he-1` reads Hebrew with no language |
| Hebrew on screen with other speech | the event `ocr_picked` names `marks` or `metadata`, `screen.ocr` is `surya-2.5+apple-vision` and the Hebrew lines are by `surya-2.5`; with Hebrew off, Vision's lines and a gap that starts `screen not read in Hebrew,` | whether Vision marks a made card depends on the macOS release, and a real post costs Instagram requests. `tests/test_screen_drawn.py` runs Vision on drawn stills |
| `--reread-screen` of a link | a done link's screen is read again from a new download | it costs a new fetch, and a reel's takes Instagram page requests. [hebrew-screen](./hebrew-screen.md) rereads a file |
| `update` | the newest release's wheel and the newest yt-dlp installed, `status` naming the new `version` and `yt_dlp_version`, and refused while a job runs or waits | no release holds a wheel yet, so it refuses, and it replaces the pinned install your agents call |
| Sites other than Instagram, X, YouTube and TikTok | a link of each `Site` in `src/unreel/sites.py` ends `done` with its words, or refused or `failed` as its `Site` says | `hooks/links.py check` downloads the link kind of each site that has one as a save does, before the models, and the fast tests replay its recording. `NO_EXAMPLE` there names the sites with none. A full read of each costs Mac time |
| A Hebrew screen model switched | `setup --hebrew-screen-model` with another Surya model pins it and its `mmproj`, and the next `--lang he` read names it on each Surya line | another Surya revision downloads 1.4 GB. `tests/test_setup.py` switches it on fakes |
| A model file on the Mac | `setup --speech-model '<full path>'` pins the file by its SHA-256, and the next read names it | a run has no model file of its own to point at but the linked defaults. `tests/test_setup.py` switches one on fakes |
| A video that does not download | the read fails as `fetch_error` with the transcript kept, and the same read again reads only the screen | no public link serves its sound and fails its video on purpose |
