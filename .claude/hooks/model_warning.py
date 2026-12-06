import json
import re
import sys

MODEL_PROGRAMS = {"llama-server", "whisper-cli", "whisper-server"}
MODEL_WORDS = re.compile(r"surya|mlx|whisper|llama|transformers|torch", re.I)
GUARDED = ("verify.py guarded", "verify.py unreel", "bin/unreel ", "pytest", "hooks/check.py", "hooks/benchmark.py")
LEADING = re.compile(r"^(?:\w+=\S*\s+|nice\s+(?:-n\s*-?\d+\s+)?|exec\s+|time\s+|uv\s+run\s+(?:--\S+\s+)*)+")
WARNING = (
    "This command seems to start a model outside unreel's memory guard. Run model tests through "
    "`.venv/bin/python .claude/skills/verify/verify.py guarded --ceiling-mb <n> -- <command>` once `verify.py wait` "
    "finds the Mac free: it takes the turn, runs at low priority and stops the command past the memory limit."
)


def starts_a_model(command: str) -> bool:
    for segment in re.split(r"&&|\|\||[;|\n]", command):
        segment = LEADING.sub("", segment.strip())
        if any(word in segment for word in GUARDED):
            continue
        program = segment.split(" ", 1)[0].rsplit("/", 1)[-1]
        if program in MODEL_PROGRAMS:
            return True
        if program.startswith("python") and MODEL_WORDS.search(segment):
            return True
    return False


def main() -> int:
    command = json.load(sys.stdin)["tool_input"].get("command", "")
    if starts_a_model(command):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": WARNING}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
