# Contributing

Anyone may open a PR. The maintainer merges.

Read [AGENTS.md](AGENTS.md) before your first change, even without an agent:
its rules hold every change, such as one job at a time on the Mac, logged out
reads and the Instagram pace, and say why. [GLOSSARY.md](GLOSSARY.md) holds
one word per thing, for code, names, docs and PRs.
[docs/how-it-works.md](docs/how-it-works.md) says what runs on the Mac and
what leaves it.

## Develop

You need a Mac with Apple silicon and what the
[README's Install](README.md#install) needs, [uv](https://docs.astral.sh/uv/),
and a full ffmpeg on PATH, such as Homebrew's (`brew install ffmpeg`): the
verify media, the benchmark's `add` of a link and its `references`, and
`hooks/public.py` write with it. unreel's own ffmpeg only reads. Then:

```text
git clone https://github.com/BenEpstein/unreel.git && cd unreel
uv sync --locked
uv run --locked pytest -n 4 -q
```

`hooks/check.py` lists every fast test the PR check runs, in `STEPS`: lint,
format, types and Go tests besides pytest. A test that needs a one-time
download, such as TLC or Go, fails with the command that gets it.

`setup` downloads the tools from unreel's tools release, built by
`scripts/build_tools.py`, which needs the Xcode command line tools
(`xcode-select --install`) and fetches Go. A change to `ocr.swift` or to the
Funnel node's source, `src/unreel/funnel_go/`, is built by your checkout's
own `setup`: the OCR tool with `swiftc`, which needs the Xcode tools too,
and the node with Go, fetched to build it and deleted after. Before
such a change merges, a tools release is made at its last commit and
`setup.py` pins its files and `OCR_BUILT_FROM` or `NODE_BUILT_FROM`; a test
fails until then.

No test needs a model.

`uv sync` makes `.venv/bin/unreel`, your checkout's own command. It reads the
same library as your installed `unreel`, so point it at a scratch library
with `UNREEL_SETTINGS=<file>` (`unreel settings --help`).

`scripts/build_tools.py` builds ffmpeg and ffprobe from FFmpeg's pinned release
with only what unreel uses: [docs/licences.md](docs/licences.md#ffmpeg) says
what that is and what its licence asks.

## Prove it works

A change works when the real command does it on a real Mac, with the real
models and network, in a scratch library. The `verify` skill in
[.claude/skills/verify/](.claude/skills/verify/SKILL.md) drives that. Put the
proof in the PR as text, never a path to a folder on your Mac.

## A PR

- One focused change.
- Tests that each catch a real bug no other test catches, with expected
  values from outside the code under test. Extend an existing test before
  adding one.
- A conventional commit title that says why the change matters, such as
  `fix(fetch): ...`, and the template's body: the problem, the change, the
  proof, what could break.
- Other people's posts and private recordings never go in git, issues or
  PRs: numbers and record ids only. Media, models and records never enter
  git.

## What checks a PR

GitHub runs the fast tests on every PR: the tests, in 4 parts, and the Go
tests on Mac runners, and lint, format and types on Linux. A PR that changes
how unreel fetches a link or runs a model also owes real runs on the
maintainer's Mac: the maintainer runs them before merging, and their result
posts as the `unreel/check` status and a PR comment that says what changed.

## Security

Report a security hole privately, as [SECURITY.md](SECURITY.md) says, never
in a public issue.
