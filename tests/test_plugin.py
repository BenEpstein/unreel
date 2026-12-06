import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Claude Code: https://code.claude.com/docs/en/plugins/manifest-reference#standard-layout
# Codex rust-v0.172.0: DEFAULT_*_CONFIG_FILE in codex-rs/core-plugins/src/loader.rs, ./mcp.json in
# core-plugins/src/agent_plugin_manifest.rs, plugin.json in utils/plugins/src/plugin_namespace.rs,
# .codex-plugin in DISCOVERABLE_PLUGIN_MANIFEST_PATHS of exec-server-protocol/src/protocol.rs
PLUGIN_PARTS = [
    "commands",
    "agents",
    "hooks/hooks.json",
    "mcp.json",
    ".lsp.json",
    ".app.json",
    "output-styles",
    "workflows",
    "themes",
    "monitors",
    "bin",
    "plugin.json",
    ".codex-plugin",
]


def test_the_plugin_is_the_skill_and_the_server(tmp_path):
    found = [p for p in PLUGIN_PARTS if (ROOT / p).exists()]
    assert found == [], f"{found} would join the agent plugin: move it, the root is the plugin"
    tracked = subprocess.run(["git", "ls-files", "skills"], cwd=ROOT, capture_output=True, text=True, check=True)
    assert {Path(path).parts[1] for path in tracked.stdout.split()} == {"watch"}
    # Codex expands no variable in a plugin server's command or args, so sh finds the install.
    [(name, server)] = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"].items()
    assert (name, set(server)) == ("unreel", {"command", "args"})
    start = [server["command"], *server["args"]]
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    missing = subprocess.run(start, env={"HOME": str(home)}, capture_output=True, text=True)
    assert (missing.returncode, missing.stdout, missing.stderr) == (
        1,
        "",
        "unreel is not installed on this Mac: see Install at https://github.com/BenEpstein/unreel\n",
    )
    (home / ".local" / "bin" / "unreel").write_text('#!/bin/sh\necho "$@"\n')
    (home / ".local" / "bin" / "unreel").chmod(0o755)
    installed = subprocess.run(start, env={"HOME": str(home)}, capture_output=True, text=True)
    assert (installed.returncode, installed.stdout, installed.stderr) == (0, "mcp\n", "")
    assert json.loads((ROOT / ".claude" / "settings.json").read_text())["disabledMcpjsonServers"] == ["unreel"], (
        "a session in this repo would call the installed unreel's server, not its checkout's .venv/bin/unreel"
    )
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    assert set(plugin) == {"name", "description", "author", "repository", "icon"}, (
        "a component key in plugin.json (skills, hooks, mcpServers...) changes what the plugin loads"
    )
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    assert market["plugins"] == [{"name": "unreel", "source": "./"}], (
        "a component key on the marketplace entry is added to the plugin, and its skills replace skills/"
    )


def test_other_skills_stay_out_of_npx_skills():
    # npx skills offers every SKILL.md it finds in the repo that is not marked internal.
    tracked = subprocess.run(["git", "ls-files", "*SKILL.md"], cwd=ROOT, capture_output=True, text=True, check=True)
    for path in tracked.stdout.split():
        if path.startswith("skills/"):
            continue
        front = (ROOT / path).read_text().split("\n---\n", 1)[0] + "\n"
        assert "\nmetadata:\n  internal: true\n" in front, f"{path}: add metadata internal: true"
