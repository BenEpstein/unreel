# unreel

Turns a link or a media file into a record of plain files: the words said, the text on screen and the post's metadata.

## A record

**Source**:
A link or a file someone hands unreel.
_Avoid_: item, input

**Source type**:
A file, a video, an image, a PDF, an image post, a carousel or a text post. For a link, what the site answers it holds. A file is always a file.
_Avoid_: kind (a file's kind is its format, and `source.kind` says only `url` or `file`)

**File**:
A media file on the Mac, handed to unreel by its path.
_Avoid_: upload, local file

**Video**:
The source type of a link that holds one video or recording, such as an Instagram reel, a YouTube video or an X video.
_Avoid_: clip, media

**Image**:
The source type of a link straight to one JPEG, PNG or WebP file, told by its bytes. It is read as a post of one item. A file that is an image is still a file.
_Avoid_: photo, picture (that is what a record keeps)

**PDF**:
The source type of a link straight to one PDF file, told by its bytes. Each page is an item, read from its text layer, or by the OCR when it has none. A file that is a PDF is still a file.
_Avoid_: document

**Printed**:
An image or a PDF: a source whose text is on it, not said, so it has no transcript.

**Text layer**:
A PDF page's own text, read with no OCR. Its line's `ocr` is `text-layer`. A page with fewer than 20 letters or digits of its own, such as a scanned page, is rendered, read by the OCR and kept as a picture.

**Reel**:
Instagram's video. A reel is a video.
_Avoid_: short

**Site**:
Where a link comes from, such as Instagram. Some sites have their own few rules in unreel.
_Avoid_: platform, provider, extractor (that is yt-dlp's)

**Record**:
The folder unreel writes for one source.
_Avoid_: item, entry, result

**Library**:
The folder of all records, a cache: a record not read for `keep_days` is forgotten.
_Avoid_: root, store

**Forgotten**:
A record not read for `keep_days`, or one `unreel forget` named: its text, pictures, metadata and flags are gone, and its history stays. Reading its link again reads it again.

**Post**:
An image post, a carousel or a text post: a link of a site with posts, today Instagram and X, that is not one video. Its text is in the metadata. Each image is read as a picture, and each video is heard and read as a video is, its lines named by its item.
_Avoid_: photo post

**Image post**:
A post of one image.
_Avoid_: single, photo

**Carousel**:
A post of several items, images or videos or both.
_Avoid_: album, gallery, playlist (that is yt-dlp's)

**Text post**:
A post of text alone: no image and no video.
_Avoid_: tweet, status (that is X's)

**X Article**:
A long text on X that a post links to. Logged out, X gives only its title, its opening and its cover. unreel reads them from the post, the cover as its item when the post has none of its own, and a gap says the rest needs a login. Its own link is a login page.
_Avoid_: note, long post (that is a post X cuts short)

**Item**:
One image or video of a post, or one page of a PDF, numbered from 1 in its order.
_Avoid_: slide, photo, entry (that is yt-dlp's)

**Cover**:
The still a site shows for a video, or at the head of an X Article. An item of a post that is a video with no format to download is read by its cover.
_Avoid_: thumbnail (that is yt-dlp's)

**Metadata**:
The post's title, caption, uploader and length, from the site.
_Avoid_: details, meta

**Captions**:
The site's own transcript, used when it has one in the spoken language.

**Transcript**:
The words said.

**Line**:
One line of text in the transcript or the screen text, at its time. On a post it is at its item, and at its time too in a post's video.
_Avoid_: segment, row

**Chunk**:
A 10 minute piece of audio. A long job picks up from the last finished one.

**Duplicate line**:
A line Whisper wrote twice. unreel drops it.
_Avoid_: copy, passage written twice

**Frame**:
One still made ready for the OCR: taken from a video or a post's video at a set interval, the image of an item of a post, or a scanned PDF page rendered.

**Picture**:
A frame kept on the record as a small JPEG. A video or a post's video keeps one per stretch, and its last frame when that shows new words, topped up with frames spread in time to 8 a record. A post's image or a scanned PDF page keeps one per item.
_Avoid_: kept frame, image

**Stretch**:
The frames of a video from one where something new is shown, new screen text not said or a new look, until the next, at least 4 s. Its picture is one of its frames that still show what it started with: nothing new, or a build on it unless the next stretch starts on that build. Of those, it is one with the most words, the last that is at least as sharp as their median.
_Avoid_: scene, shot, segment

**Look**:
A frame's Apple Vision image feature print. Two frames look different when their looks are over 0.65 apart.
_Avoid_: fingerprint, embedding, hash

**Screen text**:
The lines read off the frames, only the new ones. Off each image of a post or page of a PDF, all of its lines.
_Avoid_: on-screen text

**Beside**:
An English video's screen read while its words are still heard, in the same job. A screen model, Surya, waits for the words to end.
_Avoid_: parallel, concurrent

**OCR**:
What reads screen text: Apple Vision, plus Surya for Hebrew, and for English when `screen_model` names one. A line's `ocr` names what read it, `text-layer` for a PDF page's own text. `show` names it once, as the record's `ocr`, and only a line another OCR read names its own.
_Avoid_: reader, screen reader

**Marks of unread Hebrew**:
What Apple Vision writes, unsure, for Hebrew it cannot read: Thai letters, or look-alike capitals. With Hebrew on, enough marked frames, or Hebrew in the metadata, have Surya read the marked frames, then the whole video when it finds Hebrew there.
_Avoid_: ghost, noise

**Hebrew on**:
Saved by `setup --with-hebrew`: the Hebrew speech model and Surya are set up and used. Off by default. Then a read with Hebrew speech fails as `not_set_up`, and Hebrew seen only on screen or in the metadata leaves a gap.

**Gap**:
Something a record is missing, such as "screen not read".

**Suspect mark**:
unreel's own doubt that a transcript is right. A hint, not a verdict.
_Avoid_: mark, warning

**Flag**:
A note from a person or a bot that a record is wrong, at a time.

**State**:
`done`, `running`, `failed` or `forgotten`.

**Failure reason**:
Why a record failed, from one list, such as `dead`.

**Fault**:
Whose fault a failure is: the source's, the site's, the Mac's, a guard's, or a stop.

## A job

**Request**:
One time someone runs unreel on a source.
_Avoid_: call, input

**Job**:
The work of making one record. Sending a failed source again starts a new job.
_Avoid_: run, item

**Attempts**:
How many jobs a record has had.
_Avoid_: tries

**Worker**:
The program doing one job, in the background.

**Stage**:
One of a job's four parts, as `status` names them: `fetch`, `words`, `screen`, `record`.

**Tool**:
One program a stage runs, such as yt-dlp or whisper.cpp.
_Avoid_: step, command (that is one of unreel's own)

**Child file**:
A file of unreel's own that runs only as a tool, in its own process, so that its memory limit can stop it. Its name ends in `_child`, such as `surya_child.py`. No other file imports it, and only a child file imports a model library.

**Turn**:
One job at a time on the Mac. The others wait their turn.
_Avoid_: lock

**Guard**:
What stops a tool past its memory limit or time limit, a job past its time limit, and a job that waits too long for headroom.
_Avoid_: guardrail, safety limit

**Memory limit**:
The most memory a tool may use.
_Avoid_: memory ceiling

**Headroom**:
Enough free memory and disk. A job waits for it before it starts.

**Scratch folder**:
Where downloads sit during a job. Emptied after.
_Avoid_: work folder

**Page cookie**:
The cookie a site gives any visitor with the page, that its video download wants back. Kept in the scratch folder for one job, today only for TikTok. Not a login.
_Avoid_: session cookie

**Heartbeat**:
A line a job writes every 30 s, so a silent log means it died.

**Library log**:
Every event of every record, and those of none, such as a guard's kill or a refused read. `unreel log --of library` prints those of none.
_Avoid_: run log

**Record log**:
Every event of one record.
_Avoid_: event log, item log

**Worker log**:
What a worker writes itself, such as a crash's traceback, `worker.log` in the record's folder. `unreel log` prints its end after the record log.

**Action**:
One command of unreel or one MCP tool call, from its start to how it ended: answered, refused or failed.
_Avoid_: call (that is its id, `call`), request (that is a read of one source), event

**Audit log**:
Every action, who ran it and how it ended, one line each, read with `unreel log` and no record.
_Avoid_: access log, history

**Block stamp**:
When a site last blocked this Mac. unreel asks that site nothing for a while after.

**Control reel**:
A reel known to work, to tell an Instagram block from a dead link.
_Avoid_: test reel

**Tools folder**:
Where `setup` puts the tools and models. `unreel uninstall` removes what unreel put there, never the library unless `--with-library`.

**Tools release**:
The GitHub release `tools-N` of unreel's own built programs, `ffmpeg`, `ffprobe`, `whisper-cli`, `unreel-ocr` and `unreel-funnel`, with the licence notices of what is built into them and the sources the LGPL asks for beside `ffmpeg`, made by `scripts/build_tools.py`. `setup` downloads each by the SHA-256 `setup.py` pins, and compiles nothing.
_Avoid_: binaries, the build

**Model**:
A file of trained weights an engine loads, named by a Hugging Face address `owner/repo/file@revision` or a full path on the Mac. Setup pins each by its commit and SHA-256 in `models/models.json`, and stores a Hugging Face one at `models/hf/<owner>/<repo>/<revision>/<file>`. A record names it `owner/repo/file@<revision, 7>`, or `<file name>@<sha256, 8>`: each chunk in `model`, and each screen line a model read in `model`. A Surya model comes with its `mmproj`, the file that turns a frame into what the model reads, found beside it and pinned with it.

**Engine**:
The program that loads a model: whisper.cpp, Apple Vision, or llama.cpp running Surya. Setup reads it from the model file's header, never from a name: a whisper.cpp ggml file, or a Surya GGUF by its architecture, `qwen35`. It refuses a model whose engine lacks what its role needs.

**Role**:
What a model is set for, one setting each: `speech_model`, which also detects the language that routes Hebrew, `hebrew_speech_model`, `screen_model`, Apple Vision or a Surya model, and `hebrew_screen_model`, a Surya model. The defaults are the known good models, measured by the benchmark and the check. Only `setup`'s flag of the same name, such as `--screen-model`, switches one.

**Model area**:
The code that decides what a model hears and sees, its limits and its guards, all in `src/unreel/model/`. So a check tells from a PR's files alone whether it touches them.

**Setting**:
A value a person may change, in the one settings file. `unreel settings` shows each with its default, bounds and meaning, and `--help` says the same.
_Avoid_: config, option (that is a flag of a command)

**Fixed value**:
A value fixed in the code on purpose, such as the chunk length or the most tokens of one MCP answer. `unreel settings` lists each with why, and a settings file that names one is refused.

## Agents

**Plugin**:
The `watch` skill in `skills/` and the MCP server in `.mcp.json`, installed as one in Claude Code or Codex. An agent with no plugin gets the skill and the server apart.

**Setup guide**:
One page of `docs/setup/`: one way to set unreel up, in numbered steps, each with what you see when it worked, and how to undo it. The set up prompt in `docs/setup/README.md` has an agent run them.

**MCP tool**:
One call the MCP server, `unreel mcp`, offers an agent, such as `read`. Each runs one `unreel` command and passes its JSON on.
_Avoid_: tool alone (that is a program a stage runs)

**Door**:
The MCP server over HTTP, `unreel mcp --http`, reached over Tailscale Serve from another device. `unreel setup --tailscale` turns it on, as a LaunchAgent that starts the server on the first request, and `--no-tailscale` turns it off. `--funnel` lets cloud clients in through the Funnel node, and `--no-funnel` turns that off.

**Device**:
A computer on the Mac owner's tailnet that calls the door, named by Tailscale. The log's `device`, `max_waiting_per_device` and the door's 5 MCP calls running at once name a device, or a cloud client as `funnel:<name>`.
_Avoid_: machine (that is this Mac, and `machine.py`), client (that is a cloud client), peer

**Cloud client**:
An agent off the tailnet, such as a claude.ai connector or a Claude Code session on the web, that calls the door through the Funnel node with its own token as `x-api-key`. Named when `unreel token` makes its token, and logged as `funnel:<name>`.
_Avoid_: device (that is on the tailnet), app

**Funnel node**:
unreel's own tailnet node, named `unreel` and tagged `tag:unreel`: the door's one entry from the internet, through Tailscale Funnel on its own port 443. The program `unreel-funnel`, written in Go on `tsnet`, which `setup --tailscale --funnel` downloads from the tools release, signs in and runs always, as the LaunchAgent `unreel.funnel`, until `--no-funnel`. It lets in only addresses in `funnel_from` with a cloud client's token, and passes them to the door's Funnel socket.
_Avoid_: proxy alone, tsidp, Funnel alone (that is Tailscale's feature)

**Door log**:
The door's own text, `door.log` in the tools folder: what its server warns of and how it crashed. A refusal at the door is in the audit log. `unreel log --of door`.

**Funnel log**:
The Funnel node's own text, `funnel.log` in the tools folder: callers it refused, at most one line of a kind a minute, and why it stopped. `unreel log --of funnel`.

**Funnel socket**:
The door's unix socket for the Funnel node alone, `run/door-funnel.sock` in the tools folder, that only the Mac owner's user opens. A call on it is a call through Funnel: the door checks its token and reads no login.
_Avoid_: Funnel port, Funnel route

## Upkeep

**Private detail scan**:
`hooks/private_scan.py`: reads a tree, the lines open PRs add and the open issues for what must not go public: the patterns the fast tests refuse in any tracked file, and, from the library, read only, a save's record id, link, post id, file name or 10 words of its text. It names where and the kind, never the value.

**Version**:
The version in `pyproject.toml`, then `+` and the commit when unreel runs from one.

**Benchmark**:
The fixed set of test files, and the runner that times them and scores their accuracy.
_Avoid_: bench

**Benchmark file**:
One file in that set.
_Avoid_: bench item

**Benchmark run**:
One pass over a benchmark file.

**Saved reel**:
A benchmark file of a reel someone would really save, fetched from its link by unreel. The baseline names its file's hash, never its record, its link or its text.

**Public benchmark file**:
A benchmark file anyone can fetch from its link, pinned by the hash of what the link served. Its reference is in git only when its licence allows.

**Draft**:
unreel's text of a benchmark file, marked `NOT CHECKED`, for a person to correct.

**Reference**:
A draft a person corrected, to score accuracy against.
_Avoid_: answer key, reference kit

**Passage**:
A 40 s piece of a long benchmark file, scored on its own.

**Error rate**:
The share of words wrong against the reference.
_Avoid_: score

**Baseline**:
Main's measured numbers for each benchmark file, in `hooks/baseline.json`, that a climb or a release reads a run against, and the bars the model run judges time and memory by.
_Avoid_: budget, row

**Fast tests**:
Lint, format, types, tests and the Funnel node's Go tests, with no network and no model: what every push runs.
_Avoid_: quick check

**Part**:
One of the equal shares GitHub splits the tests into, each run on a Mac runner of its own: `pytest --part 2/4`. A file's tests go round the parts by name, so every test is in one part.
_Avoid_: shard

**Break**:
One small edit to a line a branch changes, made on purpose by `hooks/breaks.py` to see whether a test catches it. A break no test catches is a test that cannot fail.
_Avoid_: mutant

**Real runs**:
What a PR's files owe on the Mac beyond the fast tests: the model run, or the download check.
_Avoid_: full check

**Journey**:
One path a user takes through unreel, such as reading a carousel post: a step of the verify skill's feature map, run by hand.
_Avoid_: use case

**Model run**:
5 public benchmark files run once each and compared with main's kept output, word for word and line for line.
_Avoid_: model check

**Proof**:
What a verify run keeps to show a change works.
_Avoid_: evidence

**Recording**:
What yt-dlp answered for a link kind's public post, kept in `tests/recordings/` for the fast tests.
_Avoid_: cassette, fixture

**Link kind**:
One shape of link unreel reads, as an X quote of a video or an Instagram carousel holding a video, listed in `hooks/links.py`. Finer than a source type.
_Avoid_: link type

**Download check**:
A real run that reads and downloads each link kind as a save does, with no model, and checks what came back.
_Avoid_: link check

**Made media**:
The JSON file a fast test gives the fake tools as a video: its length, what is said when, what the screen shows when.
_Avoid_: dummy file

**Formal check**:
A fast test that tries every order of a spec's steps (TLC), or many generated orders of the real code's steps (Hypothesis), against a rule.
_Avoid_: proof (that is a verify run's)
