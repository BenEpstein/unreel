# Settings

`unreel settings` prints every setting as one JSON object: its value, default, bounds, meaning and source, the file it reads, and what is fixed on purpose and why. `unreel settings set <name> <value>` checks the value against its bounds, saves it in the settings file and prints the old and the new value. A value out of bounds, a word where a number goes, an unknown name or a fixed one is refused with exit 1, and the file stays as it was. The MCP tools `settings` and `settings_set` do the same for an agent.

## Sub-features

- `settings-show`: `settings` prints every setting with its `value`, `default`, `bounds`, `meaning` and `source`, and `fixed`.
- `settings-set`: `settings set` saves a value in bounds and prints `old` and `new`, and `settings` then shows it with `source` `file`.
- `settings-refused`: a value out of bounds, a word for a number, an unknown name, a fixed name and an Instagram gap under 15 s are refused, naming why.
- `settings-mcp`: the MCP tools `settings` and `settings_set` answer as the commands do, and a refusal is a tool error.

## How to get to it (user POV)

- `unreel settings`
- `unreel settings set <name> <value>`
- An agent calls the MCP tools `settings` and `settings_set`. Over the door `settings_set` is refused: [door](./door.md).

## Driving it with verify.py

Preconditions: a run is open. It runs no job, no model and no network. It changes `max_waiting` in the scratch settings and sets it back.

- **Show.** Run `verify.py unreel settings show -- settings`. Exit 0, one JSON object. `file` is the run's settings file. `settings.library.value` is the scratch library with `source` `file`, `settings.max_waiting` has `value` 20, `default` 20, `bounds` `1 or more` and `source` `default`. `fixed.chunk_seconds.value` is 600.
- **Set.** Run `verify.py unreel settings set -- settings set max_waiting 19`. Exit 0, `{"set": "max_waiting", "old": 20, "new": 19, "file": <the run's settings file>}`. Run `verify.py unreel settings show-set -- settings`: `settings.max_waiting` has `value` 19 and `source` `file`.
- **Out of bounds.** Run `verify.py unreel settings set-zero -- settings set max_waiting 0`. Exit 1, stderr `<the run's settings file>: max_waiting must be 1 or more, got 0`.
- **A word for a number.** Run `verify.py unreel settings set-word -- settings set max_waiting many`. Exit 1, stderr `max_waiting must be a whole number, got 'many'`.
- **Unknown.** Run `verify.py unreel settings set-unknown -- settings set nope 1`. Exit 1, stderr starts `unreel settings set: unknown settings ['nope']. Known: [`.
- **Fixed.** Run `verify.py unreel settings set-fixed -- settings set chunk_seconds 300`. Exit 1, stderr `unreel settings set: chunk_seconds is fixed at 600: a half done record resumes only on the chunks it started with. Remove it`.
- **Instagram's gap.** Run `verify.py unreel settings set-gap -- settings set instagram_gap_s 5`. Exit 1, stderr starts `instagram_gap_s 5 is under the tested 15 s`.
- **Nothing changed.** Run `verify.py unreel settings show-after -- settings`: `max_waiting` is still 19, `instagram_gap_s` and every other setting as in the first step.
- **Through MCP.** Run `verify.py mcp settings mcp-show -- settings '{}'`. Exit 0, the same object as the last step. Run `verify.py mcp settings mcp-set -- settings_set '{"name": "max_waiting", "value": "20"}'`. Exit 0, `old` 19 and `new` 20. Run `verify.py mcp settings mcp-set-zero -- settings_set '{"name": "max_waiting", "value": "0"}'`. Exit 1, a tool error with the same text as the step out of bounds.

## Gotchas

- `settings set` here goes through `verify.py unreel`, so the helper's list of names `verify.py setting` allows does not apply: this journey changes only `max_waiting`. The first step's `default` source holds while the live settings file has no `max_waiting`.
- `verify.py setting` sets only the names a feature file needs and lowers a memory limit only. This journey changes `max_waiting`, which no job of a run comes near, and sets it back to 20.
- The scratch settings are the live settings with `library` and `tools` changed and the model settings `setup` saves left out, so a setting the live file holds, such as `with_hebrew` or `keep_days`, shows `source` `file` here too, and the four model settings show `default`.
- Never run `settings set` without the helper: on the live settings it changes the Mac's real limits.
