# unreel: read me first

unreel turns a link or a media file into a record: the words said, the text
on screen, the frames where the picture changed, and the post's details, kept
as plain files in one library. It runs on a Mac with Apple silicon, free and
local, only when something calls it, and leaves nothing running after. It
does not schedule, judge, summarise or describe pictures: the caller does
that.

The [README](README.md) says what it does and how to call it,
[docs/how-it-works.md](docs/how-it-works.md) what runs on the Mac and what leaves it, and
[CONTRIBUTING.md](CONTRIBUTING.md) how to set up a checkout and open a PR.
[GLOSSARY.md](GLOSSARY.md) holds one word per thing: use it in code, names,
docs and PRs. A new word goes into the glossary in the same PR.

## The Mac is shared

unreel runs on a Mac someone also uses for other work. Keep it responsive, and
never change its system settings.

- One job at a time on the whole Mac, one model in memory at a time, except
  an English video's screen, read beside its words under one memory limit,
  `memory_limit_mb`. Never start a second job, a benchmark or a check beside
  one that runs.
- Every model runs under a memory limit. A model test outside unreel runs
  through `verify.py guarded`.
- A save of the live library goes first.
- Before you use the Mac, wait for it with `verify.py wait --minutes <n>`,
  which names what holds it. `unreel status` shows the same.
- `setup` never runs under a job, and never on the live tools folder from a
  test.
- Test a checkout with its own `.venv/bin/unreel`. It shares the Mac's turn with
  the installed `unreel`, and its library and tools folder too unless
  `UNREEL_SETTINGS` names other settings, as `verify.py` does.
- Nothing of unreel stays running once a command ends, but the door and the
  Funnel node the owner of the Mac turned on, and in a checkout the fast tests
  a push started, until they post. Nothing is scheduled
  (LaunchAgent, cron) unless the owner of the Mac asks for it.
- Never write to the live library from a test: use a scratch library, as the
  `verify` skill does.

## Prove a change

- Prove it on the real Mac with the `verify` skill
  (`.claude/skills/verify/`): the real command, models and network, in a
  scratch library. Put the proof in the PR as text, never a path to a local
  folder.
- A proof takes about a minute of Mac time. A longer run needs a reason, such
  as a change that claims a speed or accuracy number.
- No test needs a model.
- The check, `unreel/check`, runs on the Mac: `hooks/check.py --help`, and
  its PR comment says what a PR owes. A push returns before its fast tests
  run: `unreel/check` is pending until they end, and names an error that
  stopped them. `check.py prove` waits for the Mac up to
  `MAC_WAIT_S` in `hooks/real_runs.py`, so give it that long.
- The benchmark is repo tooling, not a command of `unreel`:
  `hooks/benchmark.py --help`, from the checkout whose code it measures. A
  number in `hooks/baseline.json` changes only on purpose, from 3 or more
  measured runs, saying why in the PR.

## Merging

Only the maintainer merges, on `unreel/check` success on the exact head that
merges, or on a Not proven the maintainer passed. A PR from a fork, whose
hook cannot post here, waits for the maintainer's `check.py prove`.

### Passing Not proven

A Not proven is passed only for a change that moves output or `setup.py` on
purpose, never for a run that did not start or a site block: run `prove`
again. The maintainer writes their word on the PR or an issue for the head it
passes, a PR comment quotes and links it, and the maintainer merges that head.

### After a merge

`hooks/check.py main` keeps the installed `unreel` on main, which the
maintainer's agents call. After every merge, whoever merged runs it in a
clean, synced checkout of main. PRs merged one after another take one run
after the last. On Red, open a revert PR of the merge whose files match what
failed, or of each in turn when none clearly does.

## Rules

- Fail loudly: no silent fallbacks. Keep the code small.
- The repo owns its setup: `unreel setup` builds or fetches everything into
  folders unreel owns. Paths and limits live in `src/unreel/settings.py`,
  the defaults of a model's limits in `src/unreel/model/limits.py`.
- Ask before `brew install` or `sudo`. Python through uv.
- Local and free. A paid service needs a measured reason and the
  maintainer's yes.
- No credentials, cookies or tokens in the repo or on the Mac. Never use the
  macOS Keychain. Fetch logged out only: unreel holds no account, so it can
  lose none and leak none. Three exceptions: a site's page
  cookie, given to any visitor, for one job, the hashes of the door's cloud
  client tokens, and the Funnel node's own tailnet and TLS keys, in its folder
  only the owner reads.
- Instagram: one request at a time, 15 s apart across every library, and the
  control reel to tell a block from a dead reel. Instagram blocks a
  logged out reader that asks faster, and after a block unreel asks it
  nothing for a while. Instagram is reached only by
  a read of an Instagram link: a link that leads there is followed by reading
  that link, paced and judged the same way.
- Video and audio are deleted once the record is written. Media, models and
  records never enter git. Other people's posts and private recordings are
  private: numbers and record ids only in git, issues and PRs. An official
  public account's own post is not private: `hooks/links.py` and the
  recordings hold only those, their media links stripped of query strings and
  of where they were served from.

## What holds a rule

A rule held by code needs no sentence in a task. When a mistake repeats, hold
it with the highest of these that works: structure, types, a check whose
error names the fix, a test, a line here.

| Rule | Held by |
|---|---|
| One job at a time | the turn, `machine.turn_file()` |
| A check result belongs to the files it tested, kept, not retried by chance | `hooks/check.py` reads the fast tests of the commit's git tree and the real runs of the PR's own owing changes, and runs again only what never started or a site blocked, or with `--rerun '<why>'` |
| The live library goes first | `job.wait_for_turn` |
| A model runs under a memory limit | `guard.Job.run`; in `src/`, only a `*_child.py` file imports a model library and no file imports it, `tests/test_model_area.py`; outside unreel, `verify.py guarded`; the hook in `.claude/hooks/` warns a Claude session on any other model command |
| Two tools at once only for an English video's screen beside its words, and their sum under the limit | `screen.Beside` starts only on English; `guard.Job.run` sums the live tools' peaks and a just ended one's, until the other samples |
| A proof takes about a minute | `hooks/benchmark.py run` refuses a plan over 10 minutes without `--long '<why>'` |
| Proof lives in the PR | `verify.py cleanup` prints the table to paste; the check notes a PR that names a local folder |
| Every command and MCP tool call leaves one audit line, never a token or a flag's note | `cli.main` and `mcp.Server.call_tool` write it; `cli.AUDITED` and `mcp.audited` name the arguments kept, every one but a flag's note; `tests/test_audit.py` |
| Nothing of unreel lives after a command ends, except what the owner of the Mac turned on: the door's launchd socket, its server until 60 s after the last request, and the Funnel node. A push's fast tests, `check.py fast`, are repo tooling and end once they post | `tests/test_off_is_off.py`, `door.OnDemand`, `launchd.remove` |
| A page cookie lives one job, only for a site whose `Site` says `page_cookie` | `fetch.forget_page_cookie` when `job.work` ends and for the library once it holds the turn; `tests/sites/test_tiktok.py` |
| Instagram 15 s apart | the Instagram stamp in `fetch.py`, for every link `source.is_instagram` names; `tests/test_instagram_stamp.py` |
| Instagram only from an Instagram link | `fetch._refuse_followed_links`, for every link `fetch._extract` reads that is not Instagram's; `tests/test_followed.py` |
| A link reaches public addresses only | `addresses.refuse_private` in every yt-dlp process: Python's lookups and connections and libcurl's, no proxy, no outside downloader; `tests/test_private_address.py` |
| `setup` never runs under a job | `setup` refuses while a job or a benchmark run is alive |
| No test reaches the Mac's own `launchctl` or `tailscale` | the autouse `fakes` of `tests/conftest.py`, and the check after each test, `fake_tailscale.real_tools_in_reach` |
| A model, the formats yt-dlp downloads for it, its limits and its guards live in the model area, `src/unreel/model/` | `tests/test_model_area.py` |
| The door lets in only the Mac owner's login through Tailscale Serve, and on its Funnel socket only a cloud client whose `x-api-key` is its token; the socket picks the check, never a header. The Funnel node passes on only `POST /mcp` from `funnel_from`, by the caller's address as Tailscale's relay records it, with the caller's Tailscale and forwarding headers dropped. Over the door `read` takes links only, `settings_set` is refused, a device or client has at most `max_waiting_per_device` jobs waiting and `settings.MOST_CALLS_RUNNING` MCP calls running | `door.Gate`, `door_setup.client_of`, `cli.request`, `mcp.settings_set`, `src/unreel/funnel_go/main.go`; `tests/test_door.py`, `tests/test_one_job.py`, `src/unreel/funnel_go/main_test.go` |
| `setup --tailscale` takes Serve's port 8443 only while it is free or unreel's; `--no-tailscale` removes only unreel's route, and none runs `serve reset`, `tailscale funnel` or the Mac's port 443. Only `--funnel` starts the Funnel node; `--no-funnel`, `--no-tailscale` and `uninstall` stop it and sign it out before its keys are deleted | `door_setup.open_door`, `door_setup.shut_door`, `funnel.stop`, `funnel.sign_out`; `tests/test_door_setup.py`, `tests/test_funnel.py`, `tests/test_off_is_off.py` |
| A user's Funnel node is the tools release's file, pinned by hash for the one source it was built from; a changed source is built from Go and modules pinned by hash, with none of the caller's Go settings; its Go tests run offline in every check | `setup.NODE_SHA256`, `setup.NODE_BUILT_FROM`, `setup.GO_SHA256`, `src/unreel/funnel_go/go.sum`, `setup._go_environment`, the `go` step of `hooks/check.py`, `hooks/go.py`; `tests/test_setup.py`, `tests/test_funnel.py` |
| A cloud client's token is printed once and kept on the Mac only as its hash, and a cancelled one is refused at once | `door_setup.make_token`, `door_setup.cancel_token`; `tests/test_door_setup.py`, `tests/test_door.py` |
