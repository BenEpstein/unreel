"""The private detail scan: nothing of the maintainer's Mac, account or saves goes public at the flip.

`uv run --locked python hooks/private_scan.py [--ref <ref>] [--pr <n> ...] [--issues] [--words-from <folder> ...]`
scans every file of the ref's tree, the lines each named open PR adds, and with `--issues` the title, body and comments
of every open issue. It reads the library named by the settings, read only, to know the saves: their record ids, links,
post ids, file names and words, and the words of any file under a `--words-from` folder. It prints where and what kind,
never the value, and exits 1 on any finding.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from unreel import settings as settings_module
from unreel.source import source_for

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_POSTS = ("hooks/links.py", "hooks/public.json")
# Built from pieces, so this file passes its own scan.
PRIVATE = {
    "a Mac's tailnet name: write `<your-mac>.<your-tailnet>.ts.net`, or a name under `example-tailnet.ts.net`": (
        re.compile(r"(?<![\w-])(?!example-tailnet\.)[A-Za-z0-9-]+\.ts\.net\b", re.IGNORECASE)
    ),
    "a Mac's `.local` host name: write `<this Mac>`": re.compile(
        r"(?<![\w.-])[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.local\b(?![\w(-])", re.IGNORECASE
    ),
    "a link to this repo's issues or PRs, which the public repo numbers anew: say what it held in words": re.compile(
        r"github\.com/BenEpstein/unreel(?:-private)?/(?:issues|pull)/\d", re.IGNORECASE
    ),
    "an issue or PR number of this repo, which the public repo numbers anew: say what it held in words": re.compile(
        r"(?<![a-z])(?:issues?|prs?|pull) #?\d|\(#\d+\)|unreel#\d", re.IGNORECASE
    ),
    "a home folder: write `~` or `/Users/you`": re.compile(r"/Users/(?!you\b)[A-Za-z0-9._-]+"),
    "the maintainer's login or a private folder of their Mac: write `~` or `/Users/you`": re.compile(
        "be" + "nepstein" + "|_" + "staging"
    ),
    "the maintainer's first name: write `the maintainer`; the owner's full name stays as author": re.compile(
        r"(?<![A-Za-z])" + "B" + r"en(?![A-Za-z-]| Epstein)", re.IGNORECASE
    ),
    "the maintainer's own name for their Mac or agents: write `the Mac`, `this Mac` or `your agents`": re.compile(
        r"(?<![A-Za-z])(?:Mi" + r"ni|MI" + r"NI)(?![A-Za-z])|_mi" + r"ni(?![A-Za-z])|mi" + r"ni_|\b[Tt]he bo" + r"ts\b"
    ),
    "a share token, which names the account that shared the link: write a made up one, such as `igsh=x`": re.compile(
        r"[?&](?:igsh|igshid|si|stkn|share_id)=[A-Za-z0-9_-]{8,}"
    ),
    "an email address: write `you@example.com`, or the owner's GitHub noreply address": re.compile(
        r"[\w.+-]+@(?!(?:users\.)?noreply\.github\.com\b|example\.(?:com|org)\b|github\.com\b)[\w-]+(?:\.[\w-]+)*"
        r"\.(?:com|org|net|io|dev|co|il|me|ai|app|edu|gov|ac\.il)(?![\w-])",
        re.IGNORECASE,
    ),
}
RECORD = "a record id of a save in the library"
SAVED_LINK = "a link of a save in the library"
POST_ID = "the post id of a save in the library"
FILE_NAME = "the file name of a saved file"
WORDS = "10 or more words of a save in the library, one after another"
COMMIT = "a commit of this repo, which the public repo's one first commit lacks"
HEX = re.compile(r"(?<![0-9a-f])[0-9a-f]{7,40}(?![0-9a-f])")
LINK = re.compile(r"https?://[^\s<>\"'`)\]]+")
TOKEN = re.compile(r"[A-Za-z0-9_-]+")
WORD = re.compile(r"\w+")
RUN = 10


def private(text: str) -> list[tuple[int, str]]:
    return [
        (n, why) for n, line in enumerate(text.splitlines(), 1) for why, kind in PRIVATE.items() if kind.search(line)
    ]


@dataclass(frozen=True)
class Saves:
    records: frozenset[str]
    links: frozenset[str]
    post_ids: frozenset[str]
    file_names: frozenset[str]
    words: frozenset[tuple[str, ...]]


def _post_ids(link: str) -> set[str]:
    parts = urlsplit(link)
    pieces = [*parts.path.split("/"), *(v for _, _, v in (p.partition("=") for p in parts.query.split("&")))]
    return {
        p
        for p in pieces
        if len(p) >= 8 and TOKEN.fullmatch(p) and (any(c.isdigit() for c in p) or p.lower() != p != p.upper())
    }


def _id(link: str) -> str | None:
    try:
        return source_for(link).id
    except SystemExit:
        return None


def runs(text: str) -> Iterator[tuple[str, ...]]:
    words = WORD.findall(text.lower())
    return (tuple(words[i : i + RUN]) for i in range(len(words) - RUN + 1))


def _record_text(folder: Path) -> str:
    lines = []
    for name in ("transcript.jsonl", "screen.jsonl"):
        path = folder / name
        if path.exists():
            lines += [json.loads(line)["text"] for line in path.read_text().splitlines() if line.strip()]
    return "\n".join(lines)


def read_saves(library: Path, public: set[str], wanted: set[tuple[str, ...]], words_from: Iterable[Path] = ()) -> Saves:
    """The library's saves but the public posts, and the words of every file under `words_from`, such as transcripts
    kept outside the library. Of the words, only the runs `wanted` holds, to keep it small."""
    events = [json.loads(line) for line in (library / "library.jsonl").read_text().splitlines()]
    # A refused request has a source and no record id.
    sources = {(e["id"], e["source"]) for e in events if e.get("source") and e.get("id") not in public}
    links = {s for _, s in sources if re.match(r"https?://", s)}
    files = {PurePosixPath(s).name for _, s in sources if not re.match(r"https?://", s)}
    records = {id for id, _ in sources if id}
    words = {
        run for id in records if (library / id).is_dir() for run in runs(_record_text(library / id)) if run in wanted
    }
    for file in (f for folder in words_from for f in folder.rglob("*") if f.is_file()):
        words |= {run for run in runs(file.read_text(errors="ignore")) if run in wanted}
    return Saves(
        records=frozenset(records),
        links=frozenset(links),
        post_ids=frozenset(p for link in links for p in _post_ids(link)),
        file_names=frozenset(n for n in files if len(PurePosixPath(n).stem) >= 6 and PurePosixPath(n).suffix),
        words=frozenset(words),
    )


def saved(text: str, saves: Saves) -> list[tuple[int, str]]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        if any(h in saves.records for h in HEX.findall(line)):
            found.append((n, RECORD))
        if any((id := _id(link)) and id in saves.records for link in LINK.findall(line)):
            found.append((n, SAVED_LINK))
        if any(t in saves.post_ids for t in TOKEN.findall(line)):
            found.append((n, POST_ID))
        if any(name in line for name in saves.file_names):
            found.append((n, FILE_NAME))
    words = [(n, w) for n, line in enumerate(text.splitlines(), 1) for w in WORD.findall(line.lower())]
    found += [
        (words[i][0], WORDS)
        for i in range(len(words) - RUN + 1)
        if tuple(w for _, w in words[i : i + RUN]) in saves.words
    ]
    return sorted(set(found))


def commits(texts: Iterable[str]) -> set[str]:
    """Every hex token of the texts that names a commit of this repo."""
    tokens = sorted({h for text in texts for h in HEX.findall(text) if re.search("[a-f]", h) and re.search("[0-9]", h)})
    answer = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objecttype)"],
        cwd=ROOT,
        input="".join(f"{t}\n" for t in tokens),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return {t for t, kind in zip(tokens, answer, strict=True) if kind == "commit"}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def tree(ref: str) -> dict[str, bytes]:
    """Every file of the ref's tree but its links, by name."""
    entries = [e.split("\t", 1) for e in git("ls-tree", "-r", "-z", ref).split("\0") if e]
    return {
        name: subprocess.run(["git", "cat-file", "blob", oid], cwd=ROOT, capture_output=True, check=True).stdout
        for (mode, _, oid), name in ((head.split(), name) for head, name in entries)
        if mode != "120000"
    }


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def pr_texts(number: int) -> dict[str, str]:
    """The lines a PR adds, by file, and the binary files it changes, named with no text."""
    texts: dict[str, list[str]] = {}
    name = ""
    for line in gh("pr", "diff", str(number)).splitlines():
        if line.startswith("+++ "):
            name = f"PR {number} {line[6:]}"
            texts[name] = []
        elif line.startswith("Binary files "):
            texts[f"PR {number} binary {line.split(' and ')[-1].split(' differ')[0]}"] = []
        elif line.startswith("+") and name:
            texts[name].append(line[1:])
    return {k: "\n".join(v) for k, v in texts.items()}


def issue_texts() -> dict[str, str]:
    fields = "number,title,body,comments"
    issues = json.loads(gh("issue", "list", "--state", "open", "--limit", "500", "--json", fields))
    texts = {}
    for issue in issues:
        texts[f"issue {issue['number']} body"] = f"{issue['title']}\n{issue['body']}"
        for i, comment in enumerate(issue["comments"], 1):
            texts[f"issue {issue['number']} comment {i}"] = comment["body"]
    return texts


def gitleaks(files: dict[str, bytes]) -> list[str]:
    if not shutil.which("gitleaks"):
        raise SystemExit("gitleaks is not on PATH: the scan reads secrets with it, so install it first")
    with tempfile.TemporaryDirectory() as folder:
        for name, data in files.items():
            (Path(folder) / name).parent.mkdir(parents=True, exist_ok=True)
            (Path(folder) / name).write_bytes(data)
        report = Path(folder) / ".gitleaks.json"
        subprocess.run(
            [
                "gitleaks",
                "dir",
                folder,
                "--no-banner",
                "--exit-code",
                "0",
                "--report-format",
                "json",
                "--report-path",
                str(report),
            ],
            capture_output=True,
            check=True,
        )
        return [
            f"{Path(leak['File']).relative_to(folder)}:{leak['StartLine']}: a secret by gitleaks, {leak['RuleID']}"
            for leak in json.loads(report.read_text())
        ]


def scan(texts: dict[str, str], saves: Saves, pointers: set[str]) -> list[str]:
    found = []
    for where, text in texts.items():
        hits = private(text) + saved(text, saves)
        hits += [(n, COMMIT) for n, line in enumerate(text.splitlines(), 1) if pointers & set(HEX.findall(line))]
        found += [f"{where}:{n}: {why}" for n, why in sorted(set(hits))]
    return found


def _text(data: bytes) -> str:
    try:
        return data.decode()
    except UnicodeDecodeError:
        return data.decode("latin-1")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--ref", default="HEAD", help="the tree to scan, by default HEAD")
    parser.add_argument("--pr", type=int, action="append", default=[], help="an open PR whose added lines to scan")
    parser.add_argument("--issues", action="store_true", help="also scan every open issue")
    parser.add_argument(
        "--words-from", type=Path, action="append", default=[], help="a folder of private text, such as transcripts"
    )
    args = parser.parse_args(argv)
    files = tree(args.ref)
    texts = {name: _text(data) for name, data in files.items()}
    for number in args.pr:
        texts |= pr_texts(number)
    if args.issues:
        texts |= issue_texts()
    public = {id for name in PUBLIC_POSTS for link in LINK.findall(texts[name]) if (id := _id(link))}
    wanted = {run for text in texts.values() for run in runs(text)}
    saves = read_saves(settings_module.load().library, public, wanted, args.words_from)
    found = scan(texts, saves, commits(texts.values())) + gitleaks(files)
    binaries = sorted(n for n, data in files.items() if b"\0" in data[:8000])
    print(f"scanned {len(files)} files of {args.ref}, {len(args.pr)} PRs, issues: {args.issues}")
    print(f"{len(saves.records)} saves, {len(public)} public posts left out, words from {len(args.words_from)} folders")
    print("binary files, read by eye too: " + ", ".join(binaries))
    print("\n".join(found) or "no private detail found")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
