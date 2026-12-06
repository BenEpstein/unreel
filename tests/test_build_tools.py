import subprocess
from pathlib import Path

import pytest

import build_tools


def compiled(tmp_path: Path, body: str, *flags: str) -> Path:
    source = tmp_path / "main.c"
    source.write_text(f"int main(void) {{ {body} return 0; }}\n")
    binary = tmp_path / "main"
    subprocess.run(["clang", "-arch", "arm64", source, "-o", binary, *flags], check=True)
    return binary


def test_a_binary_for_macos_13_3_on_the_m1_linking_only_the_system_is_portable(tmp_path):
    assert build_tools.not_portable(compiled(tmp_path, "", "-mmacosx-version-min=13.3", "-mcpu=apple-m1")) == []


@pytest.mark.parametrize(
    "body, flags, problem",
    [
        ('__asm__ volatile("smmla v0.4s, v1.16b, v2.16b");', ["-march=armv8.6-a+i8mm"], "an M1 lacks: ['smmla']"),
        ('__asm__ volatile("ld1w {z0.s}, p0/z, [x0]");', ["-march=armv8.2-a+sve"], "an M1 lacks: ['ld1w']"),
        ("", ["-mmacosx-version-min=26.0"], "needs macOS 26.0, newer than 13.3"),
    ],
)
def test_a_binary_beyond_the_m1_or_macos_13_3_is_not_portable(tmp_path, body, flags, problem):
    flags = ["-mmacosx-version-min=13.3", *flags]
    assert problem in " ".join(build_tools.not_portable(compiled(tmp_path, body, *flags)))


def test_a_binary_that_names_no_oldest_macos_is_not_portable(tmp_path):
    binary = compiled(tmp_path, "", "-mmacosx-version-min=13.3")
    bare = tmp_path / "bare"
    subprocess.run(["vtool", "-remove-build-version", "macos", "-output", bare, binary], check=True)
    assert "needs macOS None, newer than 13.3" in build_tools.not_portable(bare)


def test_a_binary_for_an_older_macos_is_portable_as_go_builds_it(tmp_path):
    assert build_tools.not_portable(compiled(tmp_path, "", "-mmacosx-version-min=12.0")) == []


def test_a_word_a_load_reads_from_a_literal_pool_is_data_even_where_it_reads_as_sve(tmp_path):
    pool = '__asm__ volatile("ldr w1, 1f\\n b 2f\\n 1: .word 0x04200000\\n 2:" ::: "w1");'
    binary = compiled(tmp_path, pool, "-mmacosx-version-min=13.3")
    assert "add\tz0.b" in subprocess.run(["otool", "-tv", binary], capture_output=True, text=True).stdout
    assert build_tools.not_portable(binary) == []


def test_a_binary_that_needs_a_library_beside_it_is_not_portable(tmp_path):
    library = tmp_path / "libown.dylib"
    (tmp_path / "own.c").write_text("int own(void) { return 1; }\n")
    subprocess.run(["clang", "-arch", "arm64", "-dynamiclib", tmp_path / "own.c", "-o", library], check=True)
    binary = compiled(tmp_path, "", "-mmacosx-version-min=13.3", str(library))
    assert build_tools.not_portable(binary) == [f"links {library}, not a system library"]


def test_the_release_reads_only_hash_lines_from_stdout_even_when_a_build_downloads(tmp_path, monkeypatch, capsys):
    def downloads_then_builds(out: Path) -> tuple[list[Path], list[Path]]:
        print("go.tar.gz: downloading 1.0 MB from https://example.com/go.tar.gz")
        (out / "tool").write_bytes(b"tool")
        return [out / "tool"], []

    monkeypatch.setattr(build_tools, "BUILDS", {"tool": downloads_then_builds})
    monkeypatch.setattr(build_tools, "not_portable", lambda binary: [])
    monkeypatch.setattr("sys.argv", ["build_tools.py", str(tmp_path)])
    build_tools.main()
    [line] = capsys.readouterr().out.splitlines()
    assert line.split() == [
        "7c9bbe5ec9b3fb774e8fa0f54247e93c34ddf8e5d16fe3073420de0ae81a262d",
        "4",
        str(tmp_path / "tool"),
    ]
