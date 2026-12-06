"""The repo is public: no tracked file holds a detail of the maintainer's Mac, account or saves."""

import json
import subprocess
from pathlib import Path

import pytest

from private_scan import COMMIT, FILE_NAME, POST_ID, RECORD, SAVED_LINK, WORDS, commits, private, read_saves, runs, scan
from unreel.source import source_for

ROOT = Path(__file__).resolve().parents[1]


def test_no_tracked_file_holds_a_private_detail():
    names = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\0")
    found = []
    for name in filter(None, names):
        path = ROOT / name
        if path.is_symlink():
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        found += [f"{name}:{n}: {why}" for n, why in private(text)]
    assert not found, "\n".join(found)


@pytest.mark.parametrize(
    "line, kind",
    [
        ("https://mac." + "tail1a2b3c" + ".ts.net:8443/mcp", "tailnet name"),
        ("ssh mini" + ".local", "`.local` host name"),
        ("http://mini" + ".local:8765/mcp", "`.local` host name"),
        ("https://<your-mac>." + "tail1a2b3c" + ".ts.net", "tailnet name"),
        ("as issue" + " 237 says", "PR number"),
        ("before PR" + " 310", "PR number"),
        ("fix: a thing (#" + "448)", "PR number"),
        ("BenEpstein/unreel#" + "190", "PR number"),
        ("see https://github.com/BenEpstein/unreel/" + "issues/190", "issues or PRs"),
        ("https://github.com/BenEpstein/unreel-private/" + "pull/7", "issues or PRs"),
        ("/Users/" + "jane/Code", "home folder"),
        ("cd ~/Code/_" + "staging/lectures", "login or a private folder"),
        ("be" + "nepstein@mini", "login or a private folder"),
        ("That start is B" + "en's live test", "first name"),
        ("def test_a_setup_change_waits_for_b" + "en():", "first name"),
        ("waits for the Mi" + "ni to be free", "Mac or agents"),
        ("MI" + "NI_POLL_S = 10", "Mac or agents"),
        ("real_runs.wait_for_mi" + "ni(600)", "Mac or agents"),
        ("The bo" + "ts keep the unreel they had", "Mac or agents"),
        ("https://www.instagram.com/reel/x/?igsh=" + "bWFkZXVwdG9r", "share token"),
        ("https://youtu.be/x?si=" + "aBcDeFgHiJkL", "share token"),
        ("mail jane.doe" + "@gmail.com first", "email address"),
    ],
)
def test_each_private_detail_is_found_as_its_kind(line, kind):
    assert [kind in why for _, why in private(line)] == [True]


@pytest.mark.parametrize(
    "line",
    [
        "`https://<your-mac>.<your-tailnet>.ts.net:8443/mcp`",
        "mac.example-tailnet.ts.net",
        "network access to `*.ts.net`",
        "threading.local()",
        "hash 4729 of the card",
        "~/.local/bin/unreel",
        'home / ".local" / "share"',
        "/Users/you/.local/share/unreel",
        "/Users/<you>/.local/bin/unreel",
        "https://github.com/BenEpstein/unreel/blob/main/SECURITY.md",
        "https://github.com/BenEpstein/unreel/security/advisories/new",
        "https://youtu.be/x?si=abc",
        '"author": { "name": "Ben Epstein" }',
        "CC BY-SA 4.0, Orna Agmon Ben-Yehuda",
        "benchmark files",
        "read on a Mac mini",
        "Gemini, a minimum of MINIMUM",
        "as a bot does",
        "12345+you@users.noreply.github.com",
        r"from rule import NAMES\n\n\n@pytest.mark.parametrize('name', NAMES)",
    ],
)
def test_a_placeholder_or_a_public_name_is_not_private(line):
    assert not private(line)


def test_the_scan_finds_each_trace_of_a_save_and_leaves_a_public_post_alone(tmp_path):
    saved_link = "https://www.instagram.com/reel/DAbc123xyz9/"
    refused_post = "https://x.com/someone/status/1876543210987654321"
    public_link = "https://soundcloud.com/nasa/black-hole-sonification-perseus"
    said = "one two three four five six seven eight nine ten eleven twelve"
    lecture_said = "אחת שתיים שלוש ארבע חמש שש שבע שמונה תשע עשר"
    reel, public, lecture = source_for(saved_link).id, source_for(public_link).id, "0f1e2d3c4b5a6978"
    events = [
        {"id": reel, "source": saved_link},
        {"id": None, "source": refused_post},
        {"id": lecture, "source": "/Users/you/lecture-week3.m4a"},
        {"id": public, "source": public_link},
    ]
    (tmp_path / "library.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    (tmp_path / reel).mkdir()
    (tmp_path / reel / "transcript.jsonl").write_text(json.dumps({"start": 0, "text": said}) + "\n")
    (tmp_path / "kept").mkdir()
    (tmp_path / "kept" / "week3.srt").write_text(f"1\n00:00:01,000 --> 00:00:04,000\n{lecture_said}\n")
    (tmp_path / public).mkdir()
    (tmp_path / public / "transcript.jsonl").write_text(json.dumps({"start": 0, "text": said.upper()}) + "\n")
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    text = "\n".join(
        [
            f"the row of {reel}",
            "https://instagram.com/reel/DAbc123xyz9/?igsh=x",
            "a post 1876543210987654321 refused",
            "played lecture-week3.m4a",
            "one two three four five six",
            "seven eight nine ten",
            public_link,
            f"measured at {head}",
            f"quoted: {lecture_said}",
        ]
    )
    texts = {"notes.md": text}
    saves = read_saves(tmp_path, {public}, set(runs(text)), [tmp_path / "kept"])
    assert scan(texts, saves, commits(texts.values())) == [
        f"notes.md:1: {RECORD}",
        f"notes.md:2: {SAVED_LINK}",
        f"notes.md:2: {POST_ID}",
        f"notes.md:3: {POST_ID}",
        f"notes.md:4: {FILE_NAME}",
        f"notes.md:5: {WORDS}",
        f"notes.md:8: {COMMIT}",
        f"notes.md:9: {WORDS}",
    ]
