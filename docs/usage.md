# Use unreel

Commands print JSON, for you or your agent, but `setup`, `update` and
`uninstall`, which print plain lines, and `log --of door` and
`log --of funnel`, which print those programs' own text. Your agent can call
the same through its MCP tools: see [Set up unreel](setup/README.md).
`unreel --help` lists every command, and each command's `--help` its
options. `unreel settings` lists every setting, its default and its bounds.

## Your first video

```text
unreel 'https://www.youtube.com/watch?v=<id>'
```

It waits up to 60 s and prints the record's state. A longer video prints
`running` and the job goes on alone: send the same line again to see where
it is. A link that fails prints `failed` and why. unreel never retries by
itself: the same line again reads it again. Once it prints `done`:

```text
unreel show 'https://www.youtube.com/watch?v=<id>'   # the whole record as one JSON
```

For a Hebrew video, set up Hebrew first and pass `--lang he`.

## Choose a model

The defaults are the models the benchmark and the check measure: Whisper for
speech, Apple Vision for an English screen and Surya for a Hebrew one. Any
other model is your choice, unmeasured:

```text
unreel setup --speech-model ggerganov/whisper.cpp/ggml-large-v3-turbo-q5_0.bin   # a Hugging Face file
unreel setup --speech-model ~/models/ggml-small.bin                             # a file on this Mac
unreel setup --hebrew-speech-model <model>                                      # with Hebrew on
unreel setup --screen-model datalab-to/surya-ocr-2.5-gguf/surya-2.5-Q8_0.gguf    # Surya for an English screen
unreel setup --hebrew-screen-model <model>                                      # with Hebrew on
unreel setup --speech-model default                                             # back to the default
```

A Hugging Face file is pinned at the repo's newest commit, or at the one
`@<revision>` names, with its SHA-256. Setup reads its header and refuses,
naming why, a model it cannot use. No model runs in setup: the first read is
the proof, and fails loudly naming the model. A switch is refused while a job
runs or waits, and keeps the old file, so switching back downloads nothing.
Each chunk of a record names its model.

A screen model is a Surya GGUF with its one `mmproj` file beside it, under
[Surya's licence](licences.md#surya), which binds whoever downloads it. With
one set, Apple Vision still reads every frame first, and the model reads
after the words. Each line it reads names it in `model`.
