import model_warning
import pytest

UNGUARDED_SURYA_RUN = (
    "cd /Users/you/Code/unreel-worktree && "
    "/Users/you/.local/bin/unreel status | head -2 | tail -1 && "
    "UNREEL_SETTINGS=~/.cache/surya-build/settings.toml "
    "PYTHONPATH=~/.cache/surya-build/eval/variants nice -n 10 .venv/bin/python "
    "~/.cache/surya-build/eval/run_child.py ~/.cache/surya-build/eval/jpg "
    "~/.cache/surya-build/eval/surya_block1.jsonl evalvar.surya_block"
)


@pytest.mark.parametrize(
    "command, warned",
    [
        pytest.param(UNGUARDED_SURYA_RUN, True, id="the_unguarded_surya_run_of_24_nov_is_warned"),
        *(
            pytest.param(command, True, id=f"a_model_started_directly_is_warned-{i}")
            for i, command in enumerate(
                [
                    "~/.local/share/unreel/llama.cpp/build/bin/llama-server --port 8080 -m surya.gguf",
                    "uv run python -m unreel.model.surya_child frames out.jsonl",
                ]
            )
        ),
        *(
            pytest.param(command, False, id=f"reading_testing_and_guarded_runs_are_not_warned-{i}")
            for i, command in enumerate(
                [
                    "grep -n whisper-cli src/unreel/model/words.py",
                    ".venv/bin/python .claude/skills/verify/verify.py guarded --ceiling-mb 3500 -- "
                    "python run_child.py surya",
                    "uv run --locked python -m pytest -q tests/test_words.py -k whisper",
                    "uv run --locked python hooks/benchmark.py run --only lecture-slice-whispercpp --repeats 1",
                ]
            )
        ),
    ],
)
def test_a_command_that_starts_a_model_outside_the_guard_is_warned(command, warned):
    assert bool(model_warning.starts_a_model(command)) is warned
