import json
import plistlib
import stat
import sys
from dataclasses import replace

import pytest
from fake_funnel import node, short_tools
from fake_tailscale import ME, NAME, STATUS, real_tools_in_reach
from program import program

from unreel import cli, door_setup, funnel, launchd
from unreel import settings as settings_module
from unreel.settings import Settings

ADDRESS = f"https://{NAME}:8443/mcp"
OURS_WEB = {f"{NAME}:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8765"}}}}
OURS = {"TCP": {"8443": {"HTTPS": True}}, "Web": OURS_WEB}
OTHER_ON_8443 = {
    "TCP": {"8443": {"HTTPS": True}},
    "Web": {f"{NAME}:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3773"}}}},
}
FOREGROUND_ON_8443 = {"Foreground": {"session": {"TCP": {"8443": {"HTTPS": True}}}}}
# A TCP forward to the door's own port passes a caller's forged login headers straight to the Gate.
TCP_TO_THE_DOOR = {"TCP": {"8443": {"TCPForward": "127.0.0.1:8765"}}}
TCP_BESIDE_OUR_WEB = {"TCP": {"8443": {"HTTPS": True, "TCPForward": "127.0.0.1:8765"}}, "Web": OURS_WEB}


@pytest.fixture
def settings(tmp_path):
    return Settings(tools=tmp_path / "tools", library=tmp_path / "library")


def on(settings: Settings) -> None:
    door_setup.open_door(door_setup.ready(), settings, with_funnel=False)


def test_on_writes_a_launch_agent_on_launchds_socket_and_a_serve_route_to_it(
    fakes, settings, capsys, tmp_path, monkeypatch
):
    monkeypatch.setattr(launchd, "LAUNCH_AGENTS", tmp_path / "a home with none yet" / "LaunchAgents")
    on(settings)
    written = plistlib.loads(door_setup.agent_file().read_bytes())
    assert written["ProgramArguments"] == [sys.executable, "-P", "-m", "unreel", "mcp", "--http", "--launchd"]
    assert written["KeepAlive"] is False
    assert written["Sockets"] == {
        "Listeners": {"SockNodeName": "127.0.0.1", "SockServiceName": "8765", "SockFamily": "IPv4"}
    }
    assert fakes.loaded() == {f"{fakes.domain()}/unreel.door": str(door_setup.agent_file())}
    assert fakes.serve() == OURS
    assert capsys.readouterr().out == f"door: on at {ADDRESS}\n"


def test_the_launch_agent_reads_the_settings_file_setup_read(fakes, settings, monkeypatch):
    monkeypatch.setenv("UNREEL_SETTINGS", "/scratch/settings.toml")
    on(settings)
    written = plistlib.loads(door_setup.agent_file().read_bytes())
    assert written["EnvironmentVariables"]["UNREEL_SETTINGS"] == "/scratch/settings.toml"


def test_our_route_with_a_field_tailscale_added_is_still_ours(fakes, settings):
    fakes.set_serve(OURS | {"Web": {f"{NAME}:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8765", "X": 1}}}}})
    on(settings)
    assert ["tailscale", "serve", "--bg", "--https=8443", "http://127.0.0.1:8765"] not in fakes.writes()


@pytest.mark.parametrize(
    ("status", "serve", "why"),
    [
        (STATUS | {"BackendState": "NeedsLogin"}, None, "Tailscale is NeedsLogin on this Mac: log in and connect"),
        (STATUS | {"Self": ME | {"CapMap": {}}}, None, "HTTPS off, and Tailscale Serve needs it: turn on HTTPS"),
        (STATUS | {"Self": {"UserID": 7, "DNSName": f"{NAME}."}}, None, "HTTPS off, and Tailscale Serve needs it"),
        (STATUS, OTHER_ON_8443, "port 8443 of Tailscale Serve is held by another route: .*127.0.0.1:3773"),
        (STATUS, FOREGROUND_ON_8443, "port 8443 of Tailscale Serve is held by another route: .*session"),
        (STATUS, TCP_TO_THE_DOOR, "port 8443 of Tailscale Serve is held by another route: .*TCPForward"),
        (STATUS, TCP_BESIDE_OUR_WEB, "port 8443 of Tailscale Serve is held by another route: .*TCPForward"),
    ],
)
def test_on_refuses_before_setup_and_changes_nothing_when_tailscale_cannot_serve_the_door(
    fakes, run_cli, settings, monkeypatch, status, serve, why
):
    fakes.net(status, serve)
    monkeypatch.setattr(
        cli, "setup", lambda settings, turn, with_funnel, **_: pytest.fail("setup ran before the door was refused")
    )
    with pytest.raises(SystemExit, match=why):
        run_cli(settings, "setup", "--tailscale")
    assert (fakes.writes(), fakes.serve(), door_setup.agent_file().exists()) == ([], serve, False)


def test_a_launch_agent_launchd_refuses_fails_loudly_before_any_route(fakes, settings):
    fakes.refuse("bootstrap")
    with pytest.raises(SystemExit, match="launchctl bootstrap failed: bootstrap refused by the test"):
        on(settings)
    assert fakes.serve() is None


def test_off_leaves_another_route_on_8443_alone_and_still_removes_the_launch_agent(fakes, settings, capsys):
    on(settings)
    fakes.set_serve(OTHER_ON_8443)
    door_setup.shut_door()
    assert (fakes.serve(), fakes.loaded(), door_setup.agent_file().exists()) == (OTHER_ON_8443, {}, False)
    assert "port 8443 of Tailscale Serve is held by another route" in capsys.readouterr().out


def test_off_with_tailscale_down_still_removes_the_launch_agent_then_says_why(fakes, settings):
    on(settings)
    fakes.net({}, OURS)
    with pytest.raises(SystemExit, match="tailscale serve failed"):
        door_setup.shut_door()
    assert (fakes.loaded(), door_setup.agent_file().exists()) == ({}, False)


def test_status_shows_the_door_off_on_and_half_on(fakes, settings):
    assert door_setup.state() == "off"
    on(settings)
    shown: dict[str, object] = {"address": ADDRESS, "route": "ours", "funnel_socket": False}
    shown |= {"launch_agent": "loaded"}
    shown |= {"program": sys.executable, "program_found": True}
    assert door_setup.state() == shown
    fakes.set_serve(None)
    assert door_setup.state() == shown | {"route": "free"}
    fakes.net(STATUS | {"BackendState": "Stopped"}, OURS)
    unread = "unknown: Tailscale is Stopped on this Mac: log in and connect, then run it again"
    gone = {"address": None, "route": unread}
    assert door_setup.state() == shown | gone
    door_setup.agent_file().unlink()
    mend = "`setup --tailscale` or `--no-tailscale` mends it"
    file_gone = {"launch_agent": f"loaded from {door_setup.agent_file()}, which is gone: {mend}", "program": None}
    assert door_setup.state() == shown | gone | file_gone | {"program_found": False}


def test_status_names_a_launch_agent_whose_program_is_gone(fakes, settings):
    on(settings)
    door_setup.agent_file().write_bytes(plistlib.dumps({"Label": "unreel.door", "ProgramArguments": ["/gone/python"]}))
    shown = door_setup.state()
    assert isinstance(shown, dict)
    assert (shown["program"], shown["program_found"]) == ("/gone/python", False)


NODE_OFF, NODE_ON = False, True
FUNNEL_OFF = ["node stop", "off", "node sign out"]


@pytest.mark.parametrize(
    ("node", "flag", "steps"),
    [
        (NODE_OFF, [], ["setup"]),
        (NODE_OFF, ["--tailscale"], ["ready", "setup", "on"]),
        (NODE_OFF, ["--no-tailscale"], [*FUNNEL_OFF, "setup"]),
        (NODE_OFF, ["--tailscale", "--funnel"], ["ready", "setup with Funnel", "sign in", "on with Funnel", "node on"]),
        (NODE_OFF, ["--no-funnel"], ["node stop", "door without Funnel", "node sign out", "setup"]),
        (
            NODE_OFF,
            ["--tailscale", "--no-funnel"],
            ["node stop", "door without Funnel", "node sign out", "ready", "setup", "on"],
        ),
        (NODE_OFF, ["--no-tailscale", "--no-funnel"], [*FUNNEL_OFF, "setup"]),
        (NODE_ON, [], ["setup with Funnel", "node on"]),
        (NODE_ON, ["--tailscale"], ["ready", "setup with Funnel", "on with Funnel", "node on"]),
        (NODE_ON, ["--no-tailscale"], [*FUNNEL_OFF, "setup"]),
    ],
)
def test_setup_turns_the_door_and_the_funnel_node_on_or_off_only_when_asked_and_signs_out_last(
    run_cli, settings, monkeypatch, capsys, node, flag, steps
):
    done: list[str] = []
    on = [node]
    net = door_setup.Tailnet("tailscale", "owner@example.com", NAME)

    def set_up(settings, turn, with_funnel, **_):
        done.append("setup with Funnel" if with_funnel else "setup")
        return []

    monkeypatch.setattr(cli, "setup", set_up)
    monkeypatch.setattr(cli, "recheck", lambda settings: {})

    def ready() -> door_setup.Tailnet:
        done.append("ready")
        return net

    def stop() -> None:
        done.append("node stop")
        on[0] = False

    monkeypatch.setattr(door_setup, "ready", ready)
    monkeypatch.setattr(
        door_setup,
        "open_door",
        lambda net, settings, with_funnel: done.append("on with Funnel" if with_funnel else "on"),
    )
    monkeypatch.setattr(door_setup, "shut_door", lambda: done.append("off"))
    monkeypatch.setattr(door_setup, "drop_funnel_socket", lambda settings: done.append("door without Funnel"))
    monkeypatch.setattr(door_setup, "check_funnel_socket", lambda settings: None)
    monkeypatch.setattr(funnel, "runs_here", lambda settings: on[0])
    monkeypatch.setattr(funnel, "stop", stop)
    monkeypatch.setattr(funnel, "sign_in", lambda settings, net: done.append("sign in"))
    monkeypatch.setattr(funnel, "turn_on", lambda settings: done.append("node on"))
    monkeypatch.setattr(funnel, "sign_out", lambda settings: done.append("node sign out"))
    run_cli(settings, "setup", *flag)
    assert done == steps
    at = [line for line in capsys.readouterr().out.splitlines() if line.startswith("funnel: at")]
    funnel_on_the_tailnet = "ready" in steps and "node on" in steps
    assert at == (["funnel: at https://unreel.example-tailnet.ts.net/mcp"] if funnel_on_the_tailnet else [])


@pytest.mark.parametrize("flags", [["--funnel"], ["--no-tailscale", "--funnel"]])
def test_funnel_without_the_door_is_refused_before_anything_changes(fakes, run_cli, settings, flags):
    with pytest.raises(
        SystemExit,
        match="--funnel lets the door in from the internet, so it needs the door: setup --tailscale --funnel",
    ):
        run_cli(settings, "setup", *flags)
    assert fakes.writes() == []


def test_the_door_with_funnel_also_listens_on_a_socket_only_this_user_reaches_and_without_it_again_does_not(
    fakes, capsys
):
    with short_tools() as settings:
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        socket = settings.tools / "run" / "door-funnel.sock"
        sockets = plistlib.loads(door_setup.agent_file().read_bytes())["Sockets"]
        assert sockets["Funnel"] == {"SockPathName": str(socket), "SockPathMode": 384}
        assert stat.S_IMODE(socket.parent.stat().st_mode) == 0o700
        door_setup.open_door(door_setup.ready(), settings, with_funnel=False)
        assert "Funnel" not in plistlib.loads(door_setup.agent_file().read_bytes())["Sockets"]
    assert [call[1] for call in fakes.writes() if call[0] == "launchctl"] == ["bootstrap", "bootout", "bootstrap"]
    assert capsys.readouterr().out.splitlines() == [f"door: on at {ADDRESS}"] * 2


def test_the_door_with_funnel_on_again_keeps_the_socket_launchd_listens_on_and_clears_it_only_to_load_again(fakes):
    with short_tools() as settings:
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        socket = settings.tools / "run" / "door-funnel.sock"
        socket.touch()
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        kept = socket.exists()
        fakes.loaded_by_hand({})
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        assert (kept, socket.exists()) == (True, False)


def test_the_door_without_the_funnel_node_makes_no_folder_for_its_socket(fakes, settings):
    door_setup.open_door(door_setup.ready(), settings, with_funnel=False)
    assert not door_setup.funnel_socket(settings).parent.exists()


@pytest.mark.parametrize("flags, elsewhere", [([], False), (["--tailscale"], False), ([], True)])
def test_setup_while_the_funnel_node_is_on_keeps_it_and_rebuilds_it_only_from_its_own_tools_folder(
    fakes, run_cli, monkeypatch, tmp_path, flags, elsewhere
):
    built: list[bool] = []

    def set_up(settings, turn, with_funnel, **_):
        built.append(with_funnel)
        return []

    monkeypatch.setattr(cli, "setup", set_up)
    monkeypatch.setattr(cli, "recheck", lambda settings: {})
    with short_tools() as settings:
        node(settings)
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        funnel.turn_on(settings)
        run_cli(replace(settings, tools=tmp_path / "scratch") if elsewhere else settings, "setup", *flags)
        sockets = plistlib.loads(door_setup.agent_file().read_bytes())["Sockets"]
        assert (built, "Funnel" in sockets, funnel.runs_here(settings)) == ([not elsewhere], True, True)
        assert set(fakes.loaded()) == {f"{fakes.domain()}/unreel.door", f"{fakes.domain()}/unreel.funnel"}


def test_off_removes_the_funnel_socket_launchd_listened_on(fakes):
    with short_tools() as settings:
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        socket = door_setup.funnel_socket(settings)
        socket.touch()
        door_setup.shut_door()
        assert not socket.exists()


def test_a_funnel_socket_left_with_no_door_loaded_is_cleared_before_launchd_listens_on_it(fakes):
    with short_tools() as settings:
        socket = door_setup.funnel_socket(settings)
        socket.parent.mkdir(parents=True)
        socket.touch()
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        assert not socket.exists()


def test_the_door_drops_its_funnel_socket_only_while_it_is_on(fakes):
    with short_tools() as settings:
        door_setup.drop_funnel_socket(settings)
        assert (fakes.writes(), door_setup.agent_file().exists()) == ([], False)
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        door_setup.drop_funnel_socket(settings)
        assert "Funnel" not in plistlib.loads(door_setup.agent_file().read_bytes())["Sockets"]
        assert fakes.loaded() == {f"{fakes.domain()}/unreel.door": str(door_setup.agent_file())}


def test_the_door_on_a_mac_that_lost_tailscale_keeps_its_funnel_socket_and_says_how_to_turn_it_off(fakes):
    with short_tools() as settings:
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        before = door_setup.agent_file().read_bytes()
        (fakes.folder / "tailscale").unlink()
        with pytest.raises(SystemExit, match="this Mac has no Tailscale: `setup --no-tailscale` turns the door off"):
            door_setup.drop_funnel_socket(settings)
        assert door_setup.agent_file().read_bytes() == before


def test_status_says_whether_the_door_listens_for_the_funnel_node(fakes):
    with short_tools() as settings:
        door_setup.open_door(door_setup.ready(), settings, with_funnel=True)
        shown = door_setup.state()
    assert isinstance(shown, dict)
    assert shown["funnel_socket"] is True


def test_status_shows_the_cloud_clients_with_a_token_also_with_the_door_off(run_cli, settings, capsys):
    run_cli(settings, "token", "cc-cloud")
    run_cli(settings, "token", "claude-ai")
    capsys.readouterr()
    run_cli(settings, "status")
    shown = json.loads(capsys.readouterr().out)
    assert (shown["door"], shown["funnel"], shown["cloud_clients"]) == ("off", "off", ["cc-cloud", "claude-ai"])


def test_a_token_is_printed_once_and_kept_only_as_its_hash(run_cli, settings, capsys):
    run_cli(settings, "token", "claude-ai")
    printed = json.loads(capsys.readouterr().out)
    token = printed["x-api-key"]
    assert printed == {"client": "claude-ai", "x-api-key": token} and len(token) >= 43
    kept = door_setup.tokens_file()
    assert token not in kept.read_text()
    assert stat.S_IMODE(kept.stat().st_mode) == 0o600
    assert door_setup.client_of(token) == "claude-ai"
    assert door_setup.client_of(token[:-1]) is None


def test_a_second_token_for_a_client_is_refused_until_its_first_is_cancelled(run_cli, settings, capsys):
    run_cli(settings, "token", "claude-ai")
    first = json.loads(capsys.readouterr().out)["x-api-key"]
    with pytest.raises(SystemExit, match="claude-ai has a token already: `unreel token claude-ai --cancel` first"):
        run_cli(settings, "token", "claude-ai")
    run_cli(settings, "token", "claude-ai", "--cancel")
    assert json.loads(capsys.readouterr().out) == {"client": "claude-ai", "cancelled": True}
    assert door_setup.client_of(first) is None
    assert not door_setup.tokens_file().exists()
    with pytest.raises(
        SystemExit, match="no token for claude-ai: `unreel status` lists the `cloud_clients` that have one"
    ):
        run_cli(settings, "token", "claude-ai", "--cancel")
    run_cli(settings, "token", "claude-ai")
    assert door_setup.client_of(json.loads(capsys.readouterr().out)["x-api-key"]) == "claude-ai"


def test_a_token_on_a_mac_that_never_saved_a_setting_makes_its_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("UNREEL_SETTINGS", raising=False)
    monkeypatch.setattr(settings_module, "DEFAULT_FILE", tmp_path / "config" / "unreel" / "settings.toml")
    token = door_setup.make_token("claude-ai")
    assert door_setup.tokens_file() == tmp_path / "config" / "unreel" / "door-tokens.json"
    assert door_setup.client_of(token) == "claude-ai"


@pytest.mark.parametrize("name", ["Claude", "claude.ai", "-x", "a" * 33, ""])
def test_a_client_name_a_log_or_a_device_could_misread_is_refused(settings, name):
    with pytest.raises(SystemExit, match="a client's name is 1 to 32 lowercase letters, digits and -"):
        door_setup.make_token(name)
    assert not door_setup.tokens_file().exists()


def test_on_again_mends_a_half_on_door(fakes, settings):
    on(settings)
    door_setup.agent_file().unlink()
    on(settings)
    assert door_setup.agent_file().exists()
    fakes.loaded_by_hand({})
    on(settings)
    assert fakes.loaded() == {f"{fakes.domain()}/unreel.door": str(door_setup.agent_file())}


def test_on_refuses_a_route_another_program_took_after_the_check(fakes, settings):
    net = door_setup.ready()
    fakes.set_serve(OTHER_ON_8443)
    with pytest.raises(SystemExit, match="port 8443 of Tailscale Serve is held by another route"):
        door_setup.open_door(net, settings, with_funnel=False)
    assert fakes.serve() == OTHER_ON_8443


def test_off_on_a_mac_whose_tailscale_is_gone_still_removes_the_launch_agent(fakes, settings, capsys):
    on(settings)
    (fakes.folder / "tailscale").unlink()
    door_setup.shut_door()
    assert (fakes.loaded(), door_setup.agent_file().exists()) == ({}, False)
    assert capsys.readouterr().out.endswith("door: no Tailscale on this Mac, so no route to take off\ndoor: off\n")


def test_off_with_nothing_on_says_only_that_it_is_off(fakes, capsys):
    door_setup.shut_door()
    assert capsys.readouterr().out == "door: off\n"


def test_status_shows_a_launch_agent_booted_out_by_hand_as_not_loaded(fakes, settings):
    on(settings)
    fakes.loaded_by_hand({})
    shown = door_setup.state()
    assert isinstance(shown, dict)
    assert (shown["route"], shown["launch_agent"], shown["program_found"]) == ("ours", "not loaded", True)


def test_a_tailscale_that_answers_nothing_fails_loudly_with_its_words(tmp_path, monkeypatch):
    (tmp_path / "bin").mkdir()
    program(tmp_path / "bin" / "tailscale", 'import sys\nprint("The Tailscale GUI failed to start", file=sys.stderr)\n')
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    with pytest.raises(
        SystemExit,
        match="tailscale status --json answered nothing, and said on stderr: 'The Tailscale GUI failed to start'",
    ):
        door_setup.tailnet()


def test_a_path_that_reaches_the_macs_own_launchctl_or_tailscale_is_named(monkeypatch):
    assert real_tools_in_reach() == []
    with monkeypatch.context() as patched:
        patched.setenv("PATH", "/usr/bin:/bin")
        assert real_tools_in_reach() == ["launchctl at /bin/launchctl"]


def test_a_door_launchd_loaded_from_another_plist_is_named_and_on_replaces_it(fakes, settings, tmp_path):
    on(settings)
    elsewhere = tmp_path / "pytest-of-someone" / "LaunchAgents3" / "unreel.door.plist"
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_bytes(door_setup.agent_file().read_bytes())
    fakes.loaded_by_hand({f"{fakes.domain()}/unreel.door": str(elsewhere)})
    mend = "`setup --tailscale` or `--no-tailscale` mends it"
    shown = [door_setup.state()]
    elsewhere.unlink()
    shown.append(door_setup.state())
    assert [door["launch_agent"] for door in shown if isinstance(door, dict)] == [
        f"loaded from {elsewhere}: {mend}",
        f"loaded from {elsewhere}, which is gone: {mend}",
    ]
    on(settings)
    assert fakes.loaded() == {f"{fakes.domain()}/unreel.door": str(door_setup.agent_file())}


def test_a_launchctl_print_that_names_no_plist_fails_loudly(fakes):
    (fakes.folder / "launchctl").unlink()
    program(fakes.folder / "launchctl", "print('unreel.door = { state = running }')\n")
    with pytest.raises(SystemExit, match=rf"launchctl print {fakes.domain()}/unreel.door named no plist path"):
        door_setup.state()
