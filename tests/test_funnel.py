import contextlib
import plistlib
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest
from fake_funnel import FUNNEL_NAME, GO, go, go_calls, node, node_calls, short_tools
from fake_tailscale import NAME, OWNER
from program import program

import check
from unreel import cli, door_setup, funnel, launchd, setup
from unreel.settings import Settings

ANTHROPIC = "160.79.104.0/21 153.61.208.0/20"
REPO = Path(__file__).parents[1]
NET = door_setup.Tailnet("tailscale", OWNER, NAME)
OMITTED = (
    "ts_omit_advertiseexitnode,ts_omit_advertiseroutes,ts_omit_appconnectors,ts_omit_c2n,ts_omit_capture,"
    "ts_omit_clientupdate,ts_omit_debug,ts_omit_drive,ts_omit_identityfederation,ts_omit_logtail,ts_omit_netlog,"
    "ts_omit_oauthkey,ts_omit_outboundproxy,ts_omit_portmapper,ts_omit_posture,ts_omit_relayserver,ts_omit_ssh,"
    "ts_omit_syspolicy,ts_omit_taildrop,ts_omit_useexitnode,ts_omit_wakeonlan,ts_omit_webbrowser,ts_omit_webclient"
)


@pytest.fixture
def settings(tmp_path):
    return Settings(tools=tmp_path / "tools", library=tmp_path / "library")


@pytest.fixture
def short():
    with short_tools() as settings:
        yield settings


def agent() -> dict[str, Any]:
    written: dict[str, Any] = plistlib.loads(launchd.file(funnel.LABEL).read_bytes())
    return written


def test_sign_in_keeps_the_keys_in_a_folder_only_this_user_reads_and_passes_no_tailscale_setting(
    settings, monkeypatch, capsys
):
    monkeypatch.setenv("TS_ALLOW_SELF_INGRESS", "1")
    monkeypatch.setenv("TSNET_FORCE_LOGIN", "1")
    node(settings)
    funnel.sign_in(settings, NET)
    assert stat.S_IMODE(funnel.state_folder(settings).stat().st_mode) == 0o700
    [call] = node_calls(settings)
    assert call["args"][0] == "login"
    assert [name for name in call["env"] if name.startswith("TS")] == []
    said = capsys.readouterr().out
    assert '  "tagOwners": {"tag:unreel": ["owner@example.com"]}\n' in said
    assert '  "nodeAttrs": [{"target": ["tag:unreel"], "attr": ["funnel"]}]\n' in said
    assert '  "tests": [{"src": "tag:unreel", "deny": ["owner@example.com:22", ' in said
    assert 'each "src": ["*"] made "src": ["autogroup:member"]' in said
    assert said.endswith(
        "save the policy with these lines first, then open the link the node unreel prints, "
        "as owner@example.com: Tailscale refuses tag:unreel until the policy has it\n"
    )


def test_a_node_that_signs_in_under_another_name_is_refused(settings):
    node(settings, name="unreel-1.example-tailnet.ts.net")
    with pytest.raises(SystemExit, match=f"signed in as 'unreel-1.example-tailnet.ts.net', not {FUNNEL_NAME}"):
        funnel.sign_in(settings, NET)


def test_a_node_that_does_not_sign_in_says_so(settings):
    node(settings)
    (funnel.program(settings).parent / "node-refuses").touch()
    with pytest.raises(SystemExit, match="the node did not sign in, or the tailnet does not let it serve, exit 1"):
        funnel.sign_in(settings, NET)


def test_a_sign_in_no_one_finishes_says_so(settings, monkeypatch):
    monkeypatch.setattr(funnel, "SIGN_IN_LIMIT_S", 0.5)
    node(settings)
    (funnel.program(settings).parent / "node-hangs").touch()
    with pytest.raises(SystemExit, match=r"no one opened the sign-in link in 0\.5 s: run it again"):
        funnel.sign_in(settings, NET)


def test_sign_in_leaves_a_running_node_alone_and_signs_a_stopped_one_in_with_its_agent_out(fakes, short):
    node(short)
    funnel.sign_in(short, NET)
    funnel.turn_on(short)
    funnel.sign_in(short, NET)
    assert [call["args"][0] for call in node_calls(short)] == ["login"]
    fakes.stopped_by_itself(f"{fakes.domain()}/unreel.funnel")
    funnel.sign_in(short, NET)
    assert [call["args"][0] for call in node_calls(short)] == ["login", "login"]
    assert fakes.loaded() == {}


def test_on_starts_the_node_that_restarts_only_on_failure_and_twice_changes_nothing(fakes, short):
    node(short)
    funnel.log_file(short).touch(mode=0o644)
    funnel.turn_on(short)
    funnel.turn_on(short)
    assert fakes.loaded() == {f"{fakes.domain()}/unreel.funnel": str(launchd.file(funnel.LABEL))}
    assert [call[1] for call in fakes.writes()] == ["bootstrap"]
    written = agent()
    assert written["ProgramArguments"][1] == "serve"
    assert written["ProgramArguments"][-4:-2] == ["-tokens", str(door_setup.tokens_file())]
    assert written["ProgramArguments"][-2:] == ["-from", ANTHROPIC]
    assert (written["RunAtLoad"], written["KeepAlive"]) == (True, {"SuccessfulExit": False})
    assert [name for name in written["EnvironmentVariables"] if name.startswith("TS")] == []
    assert stat.S_IMODE(funnel.log_file(short).stat().st_mode) == 0o600


def test_on_starts_again_a_node_that_stopped_for_a_person(fakes, short):
    node(short)
    funnel.turn_on(short)
    target = f"{fakes.domain()}/unreel.funnel"
    fakes.stopped_by_itself(target)
    funnel.turn_on(short)
    assert fakes.running() == [target]


def test_a_new_build_restarts_the_node(fakes, short, monkeypatch):
    node(short)
    funnel.turn_on(short)
    monkeypatch.setattr(funnel, "source_digest", lambda: "a newer source")
    funnel.stamp(short).write_text("a newer source")
    funnel.turn_on(short)
    assert [call[1] for call in fakes.writes()] == ["bootstrap", "bootout", "bootstrap"]


@pytest.mark.parametrize("gone", [funnel.program, funnel.stamp])
def test_a_node_without_its_program_or_its_stamp_is_not_built(settings, gone):
    node(settings)
    gone(settings).unlink()
    assert not funnel.is_built(settings)


def test_a_change_to_a_file_go_builds_from_means_the_node_is_not_built_from_it_and_a_tests_change_does_not(
    settings, tmp_path, monkeypatch
):
    source = tmp_path / "funnel_go"
    shutil.copytree(funnel.SOURCE, source)
    monkeypatch.setattr(funnel, "SOURCE", source)
    node(settings)
    (source / "main_test.go").write_text((source / "main_test.go").read_text() + "\n")
    built = funnel.is_built(settings)
    (source / "go.mod").write_text((source / "go.mod").read_text() + "\n")
    assert (built, funnel.is_built(settings)) == (True, False)


def test_status_names_a_node_launchd_runs_from_a_plist_that_is_gone(fakes, short):
    node(short)
    funnel.turn_on(short)
    launchd.file(funnel.LABEL).unlink()
    shown = funnel.state(short)
    assert isinstance(shown, dict)
    gone = f"loaded from {launchd.file(funnel.LABEL)}, which is gone: {funnel.MEND} mends it"
    assert (shown["launch_agent"], shown["from"], shown["open_to_all"]) == (gone, None, False)


def test_on_refuses_a_node_built_from_another_source(fakes, short):
    node(short)
    funnel.stamp(short).write_text("an older source")
    with pytest.raises(SystemExit, match="is not built from this unreel: run setup --tailscale --funnel"):
        funnel.turn_on(short)
    assert (fakes.loaded(), funnel.runs_here(short)) == ({}, False)


def test_off_stops_the_node_then_signs_it_out_before_its_keys_are_deleted_and_twice_does_nothing_more(
    fakes, short, capsys
):
    node(short)
    funnel.sign_in(short, NET)
    funnel.turn_on(short)
    for _ in range(2):
        funnel.stop()
        funnel.sign_out(short)
    assert [call["args"][0] for call in node_calls(short)] == ["login", "logout"]
    assert (fakes.loaded(), funnel.runs_here(short), funnel.state_folder(short).exists()) == ({}, False, False)
    assert funnel.state(short) == "off"
    assert capsys.readouterr().out.endswith(
        "funnel: off\n"
        "funnel: Tailscale keeps a signed out device, and its name: if https://login.tailscale.com/admin/machines "
        "lists unreel or unreel-<n>, remove it\n"
        "funnel: off\n"
    )


@pytest.mark.parametrize(
    ("trouble", "said"),
    [("node-refuses", "the control server did not answer"), ("node-hangs", "Tailscale did not answer in 0.5 s")],
)
def test_sign_out_keeps_the_keys_and_says_why_when_tailscale_does_not_take_it(short, monkeypatch, trouble, said):
    monkeypatch.setattr(funnel, "SIGN_OUT_LIMIT_S", 0.5)
    node(short)
    funnel.sign_in(short, NET)
    (funnel.program(short).parent / trouble).touch()
    with pytest.raises(SystemExit, match=rf"did not sign out, so its keys stay in .*{said}"):
        funnel.sign_out(short)
    assert (funnel.state_folder(short) / "tailscaled.state").exists()


def test_sign_out_with_keys_and_no_node_to_sign_them_out_refuses(short):
    node(short)
    funnel.sign_in(short, NET)
    funnel.program(short).unlink()
    with pytest.raises(SystemExit, match="cannot sign out: run setup --tailscale --funnel, then --no-funnel"):
        funnel.sign_out(short)
    assert funnel.state_folder(short).exists()


@pytest.mark.parametrize(
    ("from_", "open_to_all"),
    [(ANTHROPIC, False), ("", False), ("0.0.0.0/0", True), ("::/0", True), ("0.0.0.0/0 ::/0", True)],
)
def test_status_shows_whom_the_node_lets_in_and_any_network_of_every_address(short, from_, open_to_all):
    node(short)
    funnel.turn_on(Settings(tools=short.tools, library=short.library, funnel_from=from_))
    assert funnel.state(short) == {
        "address": f"https://{FUNNEL_NAME}/mcp",
        "launch_agent": "loaded",
        "running": True,
        "from": from_,
        "open_to_all": open_to_all,
        "built": True,
    }


def test_a_door_socket_path_macos_cannot_hold_is_refused_before_setup(fakes, run_cli, tmp_path, monkeypatch):
    settings = Settings(tools=tmp_path / ("t" * 100), library=tmp_path / "library")
    monkeypatch.setattr(cli, "setup", lambda settings, turn, with_funnel, **_: pytest.fail("setup ran"))
    with pytest.raises(SystemExit, match=r"door-funnel.sock is \d+ bytes, and macOS takes 103: set a shorter tools"):
        run_cli(settings, "setup", "--tailscale", "--funnel")
    assert (fakes.writes(), door_setup.agent_file().exists()) == ([], False)


@pytest.mark.parametrize(("length", "refused"), [(103, False), (104, True)])
def test_the_doors_funnel_socket_path_may_be_103_bytes_and_no_more(length, refused):
    settings = Settings(tools=Path("/" + "t" * (length - len("//run/door-funnel.sock"))), library=Path("/library"))
    assert len(str(door_setup.funnel_socket(settings)).encode()) == length
    with pytest.raises(SystemExit, match="macOS takes 103") if refused else contextlib.nullcontext():
        door_setup.check_funnel_socket(settings)


def test_go_runs_offline_with_none_of_the_callers_go_settings(tmp_path, monkeypatch):
    for name, value in {"GOFLAGS": "-mod=mod", "GOPROXY": "direct", "GONOSUMDB": "*", "GOINSECURE": "*"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("GOTOOLCHAIN", "go1.99.0")
    monkeypatch.setenv("OTHER_SECRET", "x")
    folder = tmp_path / "go"
    go(folder)
    (folder / "path" / "pkg" / "mod").mkdir(parents=True)
    setup.test_node(folder)
    [call] = go_calls(folder)
    assert call["args"] == ["test", "-count=1", f"-tags={OMITTED}", "."]
    assert Path(call["cwd"]).resolve() == funnel.SOURCE.resolve()
    env = call["env"]
    assert {name: env[name] for name in ["GOFLAGS", "GOPROXY", "GONOSUMDB", "GOINSECURE", "GOTOOLCHAIN", "GOENV"]} == {
        "GOFLAGS": "-mod=readonly -modcacherw",
        "GOPROXY": "off",
        "GONOSUMDB": "",
        "GOINSECURE": "",
        "GOTOOLCHAIN": "local",
        "GOENV": "off",
    }
    assert "OTHER_SECRET" not in env


def test_no_test_downloads_from_the_internet_or_runs_a_go_that_is_not_the_fake(tmp_path):
    tarball = setup.Download(tmp_path / "go.tar.gz", "https://go.dev/dl/go.tar.gz", "0" * 64, 1)
    with pytest.raises(AssertionError, match=r"a test reached the internet for https://go\.dev/dl/go\.tar\.gz"):
        setup._download(tarball)
    real = tmp_path / "go" / "go" / "bin" / "go"
    real.parent.mkdir(parents=True)
    real.write_text("not the fake")
    with pytest.raises(AssertionError, match=r"a test reached a real Go at .*: a test.s Go is fake_funnel\.go"):
        setup.fetch_go(tmp_path / "go")


def test_go_is_fetched_by_the_sha256_go_dev_lists_for_it(tmp_path, monkeypatch):
    fetched: list[setup.Download] = []

    def download(tarball: setup.Download) -> None:
        fetched.append(tarball)
        staged = tmp_path / "staged"
        (staged / "go" / "bin").mkdir(parents=True)
        program(staged / "go" / "bin" / "go", GO)
        tarball.file.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["tar", "-czf", str(tarball.file), "-C", str(staged), "go"], check=True)

    monkeypatch.setattr(setup, "_download", download)
    folder = tmp_path / "go"
    setup.fetch_go(folder)
    [tarball] = fetched
    assert (tarball.url, tarball.sha256, tarball.file.exists()) == (
        "https://go.dev/dl/go1.27.4.darwin-arm64.tar.gz",
        "91a44a2b8a716600ad94a4f143e156116620db8828086a6e3602291be9bd0bb4",
        False,
    )
    assert [call["args"] for call in go_calls(folder)] == [["version"], ["mod", "download"]]


def test_a_go_whose_unpack_was_cut_short_is_unpacked_again(tmp_path, monkeypatch):
    folder, staged = tmp_path / "go", tmp_path / "staged" / "go"
    for at in (folder / "go" / "bin", staged / "bin"):
        at.mkdir(parents=True)
    program(staged / "bin" / "go", GO)
    (staged / "last").write_text("the last file")

    def download(tarball: setup.Download) -> None:
        subprocess.run(["tar", "-czf", str(tarball.file), "-C", str(staged.parent), "go"], check=True)

    run = subprocess.run

    def cut_short(command: list[str], **options: Any) -> Any:
        if command[:2] != ["tar", "-xzf"]:
            return run(command, **options)
        program(folder / "go" / "bin" / "go", GO)
        raise KeyboardInterrupt

    monkeypatch.setattr(setup, "_download", download)
    with monkeypatch.context() as killed, pytest.raises(KeyboardInterrupt):
        killed.setattr("unreel.setup.subprocess.run", cut_short)
        setup.fetch_go(folder)
    setup.fetch_go(folder)
    assert (folder / "go" / "last").read_text() == "the last file"


def test_build_fetches_through_the_proxy_checked_by_the_sum_database_and_builds_once_per_source(settings):
    folder = settings.tools / "go"
    go(folder)
    setup.build_node(settings)
    assert not folder.exists()
    setup.build_node(settings)
    calls = go_calls(folder)
    assert [call["args"][0] for call in calls] == ["version", "mod", "build"]
    fetched = calls[1]["env"]
    assert (fetched["GOPROXY"], fetched["GOSUMDB"]) == ("https://proxy.golang.org", "sum.golang.org")
    assert funnel.program(settings).read_text() == "built"


def test_a_read_only_go_an_older_setup_left_is_deleted_when_the_node_is_built(settings):
    folder = settings.tools / "go"
    module = folder / "path" / "pkg" / "mod" / "tailscale.com@v1.106.3" / "go.mod"
    module.parent.mkdir(parents=True)
    module.write_text("module tailscale.com")
    module.parent.chmod(0o555)
    node(settings)
    setup.build_node(settings)
    assert (folder.exists(), go_calls(folder)) == (False, [])


def test_a_failed_build_deletes_go_too(settings):
    folder = settings.tools / "go"
    (go(folder).parent / "version").write_text("go version go1.26.0 darwin/arm64")
    with pytest.raises(SystemExit, match=re.escape("is 'go version go1.26.0 darwin/arm64', not go1.27.4: delete")):
        setup.build_node(settings)
    assert (folder.exists(), funnel.is_built(settings)) == (False, False)


@pytest.mark.parametrize("with_funnel", [False, True])
def test_setup_builds_the_node_only_with_the_funnel(settings, monkeypatch, with_funnel):
    monkeypatch.setattr(setup, "_install", lambda settings, chosen, with_funnel: None)
    go(settings.tools / "go")
    setup.setup(settings, with_funnel=with_funnel)
    assert funnel.is_built(settings) == with_funnel


@pytest.mark.parametrize("missing", ["go", "modules"])
def test_the_go_check_without_go_or_without_its_modules_refuses(tmp_path, missing):
    folder = tmp_path / "go"
    if missing == "go":
        (folder / "path" / "pkg" / "mod").mkdir(parents=True)
    else:
        go(folder)
    with pytest.raises(SystemExit, match=r"no Go or no modules for the Funnel node .*hooks/go.py fetch"):
        setup.test_node(folder)


def test_the_checks_go_step_runs_the_nodes_go_tests_with_unreels_go(tmp_path, monkeypatch):
    home = tmp_path / "home"
    folder = home / ".cache" / "unreel" / "go"
    go(folder)
    (folder / "path" / "pkg" / "mod").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    ran = check.step(check.STEPS["go"], REPO)
    assert (ran["ok"], [call["args"][0] for call in go_calls(folder)]) == (True, ["test"])


def test_every_feature_the_build_leaves_out_is_one_the_go_test_checks_is_out():
    go_test = (funnel.SOURCE / "main_test.go").read_text()
    assert sorted(re.findall(r'"(\w+)": buildfeatures\.Has', go_test)) == sorted(funnel.OMIT)
