import json
import sys
from dataclasses import fields
from pathlib import Path

import pytest

from unreel import cli, settings
from unreel.settings import Settings


@pytest.fixture
def named(tmp_path, monkeypatch):
    file = tmp_path / "settings.toml"
    file.touch()
    monkeypatch.setenv("UNREEL_SETTINGS", str(file))
    monkeypatch.setattr(settings, "mac_memory_mb", lambda: 16384)
    return file


@pytest.fixture
def load(named):
    def load(text):
        named.write_text(text)
        return settings.load()

    return load


@pytest.mark.parametrize("name", ["chunk_seconds", "heartbeat_s", "niceness", "mcp_calls_per_device"])
def test_a_fixed_value_in_the_file_or_set_is_refused_as_fixed(load, name):
    with pytest.raises(SystemExit, match=rf"{name} is fixed at \d+: .*\. Remove it"):
        load(f"{name} = 30\n")
    with pytest.raises(SystemExit, match=rf"{name} is fixed at"):
        settings.set_value(name, "30")


@pytest.mark.parametrize(
    "text, refused",
    [
        pytest.param("max_retrys = 5\n", "unknown settings", id="a_misspelled_setting_is_refused"),
        *(
            pytest.param(line + "\n", "must be", id=f"a_setting_of_the_wrong_type_is_refused-{line}")
            for line in ['min_free_disk_gb = "5"', "min_free_disk_gb = 5.0", "min_free_disk_gb = true", "library = 7"]
        ),
        *(
            pytest.param(line + "\n", rf"{named} must", id=f"a_value_that_cannot_work_is_refused_by_name-{line}")
            for line, named in [
                ("memory_limit_mb = 0", "memory_limit_mb"),
                ("memory_limit_mb = 16385", "memory_limit_mb"),
                ("screen_model_memory_limit_mb = 16385", "screen_model_memory_limit_mb"),
                ("whisper_threads = 0", "whisper_threads"),
                ("job_time_limit_s = 0", "job_time_limit_s"),
                ("min_free_disk_gb = -1", "min_free_disk_gb"),
                ("scratch_cap_gb = 0", "scratch_cap_gb"),
                ("instagram_gap_s = -1", "instagram_gap_s"),
                ("screen_every_s = 0", "screen_every_s"),
                ("screen_max_side = 1", "screen_max_side"),
                ("screen_model_frames_at_once = 0", "screen_model_frames_at_once"),
                ("screen_model_frames_at_once = 5", "screen_model_frames_at_once"),
                ('speech_model = "owner/../ggml-model.bin"', "speech_model"),
                ('speech_model = "ggml-model.bin"', "speech_model"),
                ('hebrew_screen_model = "apple-vision"', "hebrew_screen_model"),
                ('screen_model = "vision"', "screen_model"),
                ('library = ""', "library"),
                ('library = "relative/library"', "library"),
                ('max_download = "0"', "max_download"),
                ('max_download = "2GB"', "max_download"),
                ('max_download = "0.5"', "max_download"),
                ('control_reel = "not a link"', "control_reel"),
                ("max_waiting = 0", "max_waiting"),
                ("max_waiting_per_device = 0", "max_waiting_per_device"),
                ("max_waiting_per_device = 21", "max_waiting_per_device"),
                ("site_block_s = 0", "site_block_s"),
                ("keep_days = 0", "keep_days"),
                ('keep_days = "never"', "keep_days"),
                ('max_waiting = "forever"', "max_waiting"),
                ('funnel_from = "anthropic"', "funnel_from"),
                ('funnel_from = "160.79.104.0/33"', "funnel_from"),
                ('funnel_from = "160.79.104.1/21"', "funnel_from"),
                ('funnel_from = "160.79.104.0/21,153.61.208.0/20"', "funnel_from"),
                # Each of these Go's netip.ParsePrefix refuses, as TestGoRefusesTheNetworksSettingsRefuses holds.
                ('funnel_from = "160.79.104.5"', "funnel_from"),
                ('funnel_from = "160.79.104.0/255.255.248.0"', "funnel_from"),
                ('funnel_from = "160.79.104.0/021"', "funnel_from"),
                ('funnel_from = "fe80::%en0/64"', "funnel_from"),
            ]
        ),
    ],
)
def test_a_setting_that_is_misspelled_of_the_wrong_type_or_cannot_work_is_refused(load, text, refused):
    with pytest.raises(SystemExit, match=refused):
        load(text)


@pytest.mark.parametrize(
    "name, value",
    [
        ("min_free_disk_gb", 0),
        ("instagram_gap_s", 0),
        ("memory_limit_mb", 16384),
        ("max_download", "1.5g"),
        ("max_waiting", 1),
        ("max_waiting_per_device", 1),
        ("max_waiting_per_device", 20),
        ("site_block_s", 1),
        ("keep_days", 1),
        ("keep_days", "forever"),
        ("screen_model_frames_at_once", 1),
        ("screen_model_frames_at_once", 4),
        ("funnel_from", ""),
        ("funnel_from", "0.0.0.0/0 ::/0"),
    ],
)
def test_the_edge_of_each_range_is_accepted(load, name, value):
    assert getattr(load(f"{name} = {json.dumps(value)}\n"), name) == value


def test_a_named_settings_file_that_is_missing_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("UNREEL_SETTINGS", str(tmp_path / "nope.toml"))
    with pytest.raises(SystemExit, match="missing file"):
        settings.load()


@pytest.mark.parametrize(
    "name, text, old, new",
    [
        ("min_free_disk_gb", "5", 20, 5),
        ("keep_days", "forever", 30, "forever"),
        ("keep_days", "7", 30, 7),
        ("keep_pictures", "false", True, False),
        ("max_download", "500M", "2G", "500M"),
        ("library", "~/other", "~/.local/share/unreel/library", "~/other"),
        ("instagram_gap_s", "15", 15, 15),
    ],
)
def test_a_value_set_is_the_value_a_job_loads_and_the_old_one_is_printed(named, name, text, old, new):
    if name == "library":
        old, new = str(Path(old).expanduser()), str(Path(new).expanduser())
    assert settings.set_value(name, text) == {"set": name, "old": old, "new": new, "file": str(named)}
    assert settings.as_json(getattr(settings.load(), name)) == new


def test_set_refuses_an_instagram_gap_under_the_tested_15_s_and_leaves_the_file_as_it_was(named):
    named.write_text("instagram_gap_s = 20\n")
    with pytest.raises(SystemExit, match=r"instagram_gap_s 14 is under the tested 15 s: .* Set 15 or more$"):
        settings.set_value("instagram_gap_s", "14")
    assert named.read_text() == "instagram_gap_s = 20\n"


def test_set_repairs_a_value_this_mac_refuses(named, monkeypatch):
    named.write_text("memory_limit_mb = 99999\n")
    with pytest.raises(SystemExit, match="memory_limit_mb must be 1 to this Mac's memory, 16384 MB here"):
        settings.load()
    assert settings.set_value("memory_limit_mb", "3000")["old"] == 99999
    assert settings.load().memory_limit_mb == 3000


@pytest.mark.parametrize(
    "before, after",
    [
        (None, "with_hebrew = true\n"),
        ("# mine\nmin_free_disk_gb = 5", "# mine\nmin_free_disk_gb = 5\nwith_hebrew = true\n"),
        ("with_hebrew = false\nmin_free_disk_gb = 5\n", "with_hebrew = true\nmin_free_disk_gb = 5\n"),
        ("with_hebrew = true\n", "with_hebrew = true\n"),
    ],
)
def test_setting_a_value_keeps_every_other_line_of_the_settings_file(tmp_path, monkeypatch, before, after):
    file = tmp_path / "config" / "unreel" / "settings.toml"
    monkeypatch.setattr(settings, "DEFAULT_FILE", file)
    if before is not None:
        file.parent.mkdir(parents=True)
        file.write_text(before)
    assert settings.set_value("with_hebrew", "true")["file"] == str(file)
    assert file.read_text() == after
    assert [path.name for path in file.parent.iterdir()] == ["settings.toml"]


@pytest.mark.parametrize(
    "name, value, refused",
    [
        ("instagram_gap_s", "-1", "instagram_gap_s must be 15 or more, 0 or more written in the file by hand, got -1"),
        ("memory_limit_mb", "8193", "memory_limit_mb must be 1 to this Mac's memory, 8192 MB here, got 8193"),
        (
            "screen_model_memory_limit_mb",
            "9000",
            "screen_model_memory_limit_mb must be 1 to this Mac's memory, 8192 MB here",
        ),
        ("screen_model_frames_at_once", "5", "screen_model_frames_at_once must be 1 to 4, got 5"),
        ("min_free_disk_gb", "2.5", "min_free_disk_gb must be a whole number, got '2.5'"),
        ("keep_pictures", "yes", "keep_pictures must be true or false, got 'yes'"),
        ("max_waiting", "forever", "max_waiting must be a whole number, got 'forever'"),
        ("keep_days", "never", "keep_days must be a whole number or forever, got 'never'"),
        ("keep_days", "0", "keep_days must be 1 or more, or forever, got 0"),
        ("speech_model", "a/b/c.bin", "speech_model is changed only by `unreel setup --speech-model <model>`"),
        ("max_retrys", "5", r"unknown settings \['max_retrys'\]. Known: \['control_reel', "),
    ],
)
def test_a_value_set_that_a_job_would_refuse_is_refused_and_the_file_is_left_as_it_was(
    named, monkeypatch, name, value, refused
):
    monkeypatch.setattr(settings, "mac_memory_mb", lambda: 8192)
    named.write_text("# mine\nmin_free_disk_gb = 5\n")
    with pytest.raises(SystemExit, match=refused):
        settings.set_value(name, value)
    assert named.read_text() == "# mine\nmin_free_disk_gb = 5\n"


@pytest.mark.parametrize(
    "before, name, value",
    [
        ("  with_hebrew = false\n", "with_hebrew", "true"),
        ('control_reel = """\nhttps://www.instagram.com/reel/a/\n"""\n', "control_reel", "https://x.com/i/status/1"),
    ],
)
def test_a_setting_written_in_a_way_set_cannot_replace_is_refused_and_left_as_it_was(named, before, name, value):
    named.write_text(before)
    with pytest.raises(SystemExit, match=f"could not save {name} = .*, write it there by hand"):
        settings.set_value(name, value)
    assert named.read_text() == before


@pytest.mark.parametrize("before", ['  speech_model = "a/b/c.bin"\n', 'speech_model = """\na/b/c.bin"""\n'])
def test_a_default_that_cannot_take_a_settings_place_is_refused_and_the_file_is_left_as_it_was(named, before):
    named.write_text(before)
    with pytest.raises(SystemExit, match="could not save the default of speech_model, remove it there by hand"):
        settings.save({"speech_model": None})
    assert named.read_text() == before


def test_a_folder_with_any_letters_is_saved_as_given(named):
    assert settings.set_value("library", "/tmp/библиотека 😀")["new"] == "/tmp/библиотека 😀"


def test_settings_show_each_value_its_default_bounds_and_source_and_the_fixed_values(load):
    load("min_free_disk_gb = 5\ninstagram_gap_s = 15\n")
    shown = settings.show()
    for each in shown["settings"].values():
        assert each.pop("meaning")
    assert shown["mac_memory_mb"] == 16384
    assert shown["settings"]["min_free_disk_gb"] == {"value": 5, "default": 20, "bounds": "0 or more", "source": "file"}
    assert shown["settings"]["instagram_gap_s"] == {
        "value": 15,
        "default": 15,
        "bounds": "15 or more, 0 or more written in the file by hand",
        "source": "file",
    }
    assert shown["settings"]["screen_model_frames_at_once"] == {
        "value": 2,
        "default": 2,
        "bounds": "1 to 4",
        "source": "default",
    }
    assert shown["settings"]["memory_limit_mb"]["bounds"] == "1 to this Mac's memory"
    assert set(shown["settings"]) == {f.name for f in fields(Settings)}
    assert shown["fixed"].keys() == settings.FIXED.keys()


def test_the_command_prints_the_settings_and_saves_one(named, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["unreel", "settings", "set", "min_free_disk_gb", "4"])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out) == {"set": "min_free_disk_gb", "old": 20, "new": 4, "file": str(named)}
    monkeypatch.setattr(sys, "argv", ["unreel", "settings"])
    assert cli.main() == 0
    assert json.loads(capsys.readouterr().out)["settings"]["min_free_disk_gb"]["value"] == 4


def test_settings_help_names_every_setting_with_its_default_bounds_and_meaning_and_every_fixed_value_with_why(
    named, monkeypatch, capsys
):
    monkeypatch.setattr(sys, "argv", ["unreel", "settings", "--help"])
    with pytest.raises(SystemExit):
        cli.main()
    out = capsys.readouterr().out
    lines, words = out.splitlines(), " ".join(out.split())
    for f in fields(Settings):
        meaning = settings.RULES[f.name].meaning
        assert meaning, f.name
        assert len([line for line in lines if line.startswith(f"  {f.name} = ")]) == 1, f.name
        assert meaning in words, f.name
    assert '  library = "~/.local/share/unreel/library"  (a folder, a full path or one that starts with ~)' in lines
    for name, (value, why) in settings.FIXED.items():
        assert f"  {name} = {value}" in lines
        assert why in words, name
