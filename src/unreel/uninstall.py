import os
from pathlib import Path

from . import door_setup, funnel, machine, setup
from . import settings as settings_module
from .settings import Settings
from .setup import take_turn


def uninstall(settings: Settings, with_library: bool) -> None:
    if named := os.environ.get("UNREEL_SETTINGS"):
        raise SystemExit(
            f"uninstall refused: UNREEL_SETTINGS names {named}, and uninstall removes what the live settings name. "
            "Run it without UNREEL_SETTINGS"
        )
    turn = take_turn("uninstall")
    try:
        funnel.turn_off(settings, with_door=True)
        for path in _made(settings) + ([settings.library.resolve()] if with_library else []):
            _remove(path)
        machine.turn_file().unlink()
    finally:
        os.close(turn)
    for folder in (settings.tools, machine.FOLDER, settings_module.file().parent):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    if with_library:
        print(f"library: deleted {settings.library}")
    elif settings.library.exists():
        size = sum(file.stat().st_size for file in settings.library.rglob("*") if file.is_file())
        print(f"library: kept at {settings.library}, {size / 1e6:.1f} MB")
        if "library" in settings_module.changed(settings):
            print(f"after a reinstall, `unreel settings set library '{settings.library}'` reads it")
        else:
            print("a reinstall reads it")
    else:
        print(f"library: none at {settings.library}")
    print("then: uv tool uninstall unreel")


def _made(settings: Settings) -> list[Path]:
    return [
        *setup.folders(settings),
        *funnel.files(settings),
        door_setup.funnel_socket(settings).parent,
        settings.benchmark,
        door_setup.log_file(settings),
        door_setup.tokens_file(),
        settings_module.file(),
        machine.admit_file(),
        machine.instagram_stamp(),
        machine.block_stamp(),
        machine.runs_folder(),
        *machine.FOLDER.glob(".child*"),
    ]


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        setup.remove_tree(path)
    else:
        path.unlink(missing_ok=True)
