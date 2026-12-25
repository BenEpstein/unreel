# Uninstall

`unreel uninstall` turns the door and the Funnel node off, removes the tools, the models and the settings, keeps the library and prints where it stays, then removes the `unreel` command with `uv tool uninstall` when it runs from a uv tool install, or says it keeps a checkout's. `--with-library` deletes the records too. It is refused while a job runs, refused when `UNREEL_SETTINGS` names a settings file, since it removes what the live settings name, and fails loudly when `uv` does. [docs/setup/uninstall.md](../../../../docs/setup/uninstall.md) is the user's guide.

## Sub-features

- `uninstall-refused`: with `UNREEL_SETTINGS` set, `uninstall` and `uninstall --with-library` are refused before they touch anything. Held by the tests.
- `uninstall-live`: on the live settings, the door and the Funnel node go off, the tools, models and settings go, the library stays, and a second run says the same. The owner's step.

## How to get to it (user POV)

- `unreel uninstall [--with-library]`, as the guide says.

## Driving it with verify.py

Preconditions: none. No step here runs from a run.

- **Refused on scratch settings.** Held by `tests/test_uninstall.py`, never run from a run: on the scratch settings `uninstall` would stop the owner's launchd services and remove the turn and the other files every unreel on the Mac shares, so only the code under test stands between the step and the live Mac. Its text is `uninstall refused: UNREEL_SETTINGS names <file>, and uninstall removes what the live settings name. Run it without UNREEL_SETTINGS`.
- **The live uninstall.** The owner's step, on a Mac they can set up again, never from a run: the guide's steps 2 and 3. `door: off`, `funnel: off`, with a signed in node also `funnel: Tailscale keeps a signed out device...`, then `library: kept at <library>, <size> MB`, `a reinstall reads it`, uv's `Uninstalled 1 executable: unreel` and `command: removed`. `launchctl print gui/$UID/unreel.door` and `.../unreel.funnel` find no service, and the tools folder holds only the library. `command -v unreel` prints nothing.

## Gotchas

- `uninstall` stops the launchd services `unreel.door` and `unreel.funnel` of the user who runs it, whatever `HOME` says, so neither a scratch `HOME` nor scratch settings make it safe to run from a run.
- `tests/test_uninstall.py` and `tests/test_off_is_off.py` cover what it removes, with a fake `launchctl` and `tailscale`.
- No step here is a `verify.py` step, so `cleanup`'s table lists this journey as not run.
