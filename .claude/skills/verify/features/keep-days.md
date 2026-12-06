# The library is a cache

The library keeps a record for `keep_days` after it was last read or shown. The next job, at its start, forgets a record read longer ago: its text, pictures, metadata and flags go, and its status and record log stay: `log` prints every event it had. With `keep_days` `forever` it forgets nothing. A read of a forgotten record's link reads it again. `unreel forget` forgets one record now, or `--all`.

## Sub-features

- `keep-forever`: with `keep_days` `forever`, a job keeps a record last read years ago.
- `keep-days`: with `keep_days` 1, the next job forgets that record: `show` says `forgotten` with no transcript, metadata or pictures, its flag is gone, and its record log ends with `forgotten`.
- `keep-read-again`: a read of the forgotten record's file reads it again, `done`.
- `keep-forget`: `forget` forgets one record now, `--all` every record, and an unknown id is refused. `forget` is no MCP tool.
- `keep-no-search`: `search` is no command and no MCP tool.

## How to get to it (user POV)

- `unreel settings set keep_days <days or forever>`
- `unreel forget '<link or id>'`, `unreel forget --all`
- `unreel show '<link or id>'`, `unreel list --state forgotten`

## Driving it with verify.py

Preconditions: a run is open in which `en-video` was not read yet. It reads one made file twice, so it needs two jobs of Whisper and Vision, and two jobs that fail at once on a file that is no media. No network.

- **Read it.** Run `verify.py setting keep_days forever`. Run `verify.py media en-video`. Run `verify.py unreel keep-days read -- '<path>' --lang en --wait 120`. Exit 0, `state` `done`. Call its id `<en>`. Run `verify.py unreel keep-days flag -- flag '<en>' --note 'verify: keep flag'`. Exit 0.
- **Read it long ago.** Run `touch -t 202001010000 '<scratch library>/<en>/.read'`: its last read is in 2020.
- **Forever keeps it.** Write `one` to `<run tmp>/one.txt`. Run `verify.py unreel keep-days job-forever -- '<run tmp>/one.txt' --wait 60`. Exit 1, `state` `failed`: a job ran. Run `verify.py unreel keep-days show-forever -- show '<en>'`. Exit 0, `state` `done`, `transcript` holds `kettle`.
- **1 day forgets it.** Run `touch -t 202001010000 '<scratch library>/<en>/.read'` again: the show read it. Run `verify.py setting keep_days 1`. Write `two` to `<run tmp>/two.txt`. Run `verify.py unreel keep-days job-1-day -- '<run tmp>/two.txt' --wait 60`. Exit 1, `state` `failed`. Run `verify.py unreel keep-days show-forgotten -- show '<en>'`. Exit 0, `state` `forgotten`, `error` null, `metadata` `{}`, `transcript` and `screen_text` null, `pictures` empty. Run `verify.py unreel keep-days flags -- flag --list`: no line. Run `verify.py unreel keep-days log -- log '<en>'`: the record log stays, holding `record_written` and `flag`, and ends with `forgotten`, `by` `keep_days`. Run `ls -a '<scratch library>/<en>'`: `.lock`, `.read`, `log.jsonl`, `status.json` and `worker.log`.
- **Read it again.** Run `verify.py unreel keep-days read-again -- '<path>' --lang en --wait 120`. Exit 0, `state` `done`. Run `verify.py check keep-days <en> --state done --transcript-has 'kettle' --screen-has 'apple-vision:elephants'`. All `PASS`.
- **Forget it now.** Run `verify.py unreel keep-days forget -- forget '<en>'`. Exit 0, `{"forgot": ["<en>"]}`. Run `verify.py unreel keep-days list -- list --state forgotten`: one line, `id` `<en>`.
- **Forget them all.** Run `verify.py unreel keep-days forget-all -- forget --all`. Exit 0, `forgot` lists every record of the run but `<en>`: in a run of its own, the two `.txt` records above. Run `verify.py unreel keep-days list-after -- list`: every line `state` `forgotten`. Run `verify.py unreel keep-days forget-unknown -- forget 'aaaaaaaaaaaaaaaa'`. Exit 1, stderr `no record aaaaaaaaaaaaaaaa in <scratch library>`.
- **No search.** Run `verify.py unreel keep-days search -- search 'kettle'`. Exit 2: argparse reads `search` as a link or file and refuses the extra word. Run `verify.py mcp keep-days mcp-search -- search '{"words": "kettle"}'`. Exit 1, a tool error: `Unknown tool: search`. Run `verify.py mcp keep-days mcp-forget -- forget '{"id": "x"}'`. Exit 1, `Unknown tool: forget`: only a person at the Mac forgets.

## Gotchas

- Only a read or a `show` counts as reading a record: `list`, `log` and `flag` do not. MCP's `pictures` runs `show`, so it counts.
- A record from before `keep_days`, with no `.read` file, counts from the first job that sees it: that job stamps it and forgets nothing.
- A record a job holds is never forgotten: `forget` names it and exits 1.
