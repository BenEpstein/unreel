# Switch a model

`unreel setup --speech-model <model>` switches the Whisper model that hears speech, and `--hebrew-speech-model` the Hebrew one. `--screen-model` switches what reads an English screen, `apple-vision` or a Surya model, and `--hebrew-screen-model` the Surya model of a Hebrew one. A model is a Hugging Face file, `owner/repo/file` with an optional `@revision`, or the full path of a model file on the Mac. Setup pins its commit and SHA-256, reads its header, refuses a model its role cannot use, saves the setting, and prints it. Each chunk of a record read after names the model in `model`. `default` goes back, and the old file stays.

## Sub-features

- `switch-default`: a read on the defaults names `ggerganov/whisper.cpp/ggml-large-v3-turbo.bin@5359861` in each chunk's `model`.
- `switch-to`: `setup --speech-model` downloads the model into the tools folder, saves `speech_model`, and the next read's chunks name it.
- `switch-again`: the same switch again saves nothing and downloads nothing.
- `switch-refused`: an English only model, a model over its role's memory limit, and `settings set speech_model` are refused, and nothing changes.
- `switch-back`: `--speech-model default` removes the line, and the next read names the default again.
- `switch-screen`: `setup --screen-model` with a Surya model pins it and its `mmproj`, and the next read of an English video names `surya-2.5+apple-vision`, each Surya line naming the model in `model`.
- `switch-screen-refused`: `--hebrew-screen-model apple-vision` is refused, and nothing changes.
- `switch-hebrew-speech`: `setup --hebrew-speech-model` switches the Whisper model of Hebrew speech, and the next `--lang he` read names it.
- `switch-hebrew-off`: with Hebrew off, a Hebrew switch is refused before anything else.

## How to get to it (user POV)

- `unreel setup --speech-model <model>`, `unreel setup --hebrew-speech-model <model>`, `unreel setup --speech-model default`, and the same with `--screen-model` and `--hebrew-screen-model`.
- `unreel settings` shows `speech_model`, `hebrew_speech_model`, `screen_model` and `hebrew_screen_model` with their meaning.

## Driving it with verify.py

Preconditions: a run is open. `init` gave it a scratch tools folder, the live tools and default models linked file by file, so a switch downloads only into the scratch one, and `cleanup` deletes it. It downloads 574 MB from Hugging Face. The screen steps and the Hebrew speech steps need Hebrew on: the scratch settings keep the live `with_hebrew`, and the Hebrew speech step turns it on.

- **On the defaults.** Run `verify.py media en-video`, then `verify.py unreel switch-model default -- '<path>' --lang en --wait 300`. Exit 0, `done`. The record's `metadata.json` names `transcript.models` `["ggerganov/whisper.cpp/ggml-large-v3-turbo.bin@5359861"]`.
- **Switch.** Run `verify.py unreel switch-model switch -- setup --speech-model ggerganov/whisper.cpp/ggml-large-v3-turbo-q5_0.bin`. Exit 0. stdout has `speech_model: ggerganov/whisper.cpp/ggml-large-v3-turbo-q5_0.bin@5359861, whisper.cpp, multilingual`, a download of 574.0 MB, `ready.` and `{"set": "speech_model", "old": "ggerganov/whisper.cpp/ggml-large-v3-turbo.bin@5359861c...", "new": "ggerganov/whisper.cpp/ggml-large-v3-turbo-q5_0.bin", ...}`. The scratch tools folder's `models/models.json` holds its revision, sha256 and size.
- **Again.** Run the same switch with label `again`. Exit 0, no download and no `{"set"` line.
- **Read on it.** Run `verify.py unreel switch-model forget -- forget <id>`, then the read again with label `switched`. Exit 0, `done`, the words still hold `kettle`, and `transcript.models` names `ggerganov/whisper.cpp/ggml-large-v3-turbo-q5_0.bin@5359861`, with a lower `peak_footprint_mb`.
- **Refused.** Run `verify.py unreel switch-model english-only -- setup --speech-model ggerganov/whisper.cpp/ggml-tiny.en.bin`. Exit 1, stderr names `English only, a vocabulary of 51864`, and no file of it is downloaded. Run `verify.py unreel switch-model set -- settings set speech_model ggerganov/whisper.cpp/ggml-tiny.bin`. Exit 1, stderr ``speech_model is changed only by `unreel setup --speech-model <model>`, which fetches the model and checks it first``.
- **Back.** Run `verify.py unreel switch-model back -- setup --speech-model default`. Exit 0, `{"set": "speech_model", ..., "new": "ggerganov/whisper.cpp/ggml-large-v3-turbo.bin@5359861c..."}`, and the scratch settings file has no `speech_model` line. The q5_0 file is still in the scratch tools folder.

- **Switch the screen.** Run `verify.py unreel switch-model screen -- setup --screen-model datalab-to/surya-ocr-2.5-gguf/surya-2.5.gguf@eb78671ae9af9bdddfac2e25507c55337b6098e2`. Exit 0. stdout has `screen_model: datalab-to/surya-ocr-2.5-gguf/surya-2.5.gguf@eb78671, Surya, qwen35, datalab-to/surya-ocr-2.5-gguf/surya-2.5-mmproj.gguf@eb78671`, no download, `ready.` and `{"set": "screen_model", "old": "apple-vision", ...}`. The scratch `models/models.json` holds the pins of both files.
- **Read the screen on it.** Forget the record as above, then run the read again with label `screen-switched`. Exit 0, `done`. Run `verify.py check switch-model <id> --state done --transcript-has 'kettle' --ocr 'surya-2.5+apple-vision' --screen-has 'surya-2.5:elephants' --event screen_beside`: all `PASS`. Each `surya-2.5` line of the copied `screen.jsonl` has `"model": "datalab-to/surya-ocr-2.5-gguf/surya-2.5.gguf@eb78671"`, and the record log's `screen_beside` comes before Surya's run, after the words end.
- **Screen refused.** Run `verify.py unreel switch-model screen-refused -- setup --hebrew-screen-model apple-vision`. Exit 1, stderr names `Apple Vision has no Hebrew`.
- **Screen back.** Run `verify.py unreel switch-model screen-back -- setup --screen-model default`. Exit 0, `{"set": "screen_model", ..., "new": "apple-vision", ...}`.
- **Switch Hebrew speech.** Run `verify.py setting with_hebrew true`, then `verify.py unreel switch-model hebrew-speech -- setup --hebrew-speech-model ggerganov/whisper.cpp/ggml-large-v3-turbo-q5_0.bin`. Exit 0. stdout has `hebrew_speech_model: ggerganov/whisper.cpp/ggml-large-v3-turbo-q5_0.bin@5359861, whisper.cpp, multilingual`, `disk: 0 to download` and `{"set": "hebrew_speech_model", "old": "ivrit-ai/whisper-large-v3-turbo-ggml/ggml-model.bin@2130c78e...", ...}`: the q5_0 file of the switch above serves.
- **Read Hebrew on it.** Run `verify.py media he-video`, then `verify.py unreel switch-model hebrew-switched -- '<path>' --lang he --wait 600`. Exit 0, `done`. Run `verify.py check switch-model <id> --state done --transcript-has 'בוקר' --ocr 'surya-2.5+apple-vision' --screen-has 'surya-2.5:שלום עולם'`: all `PASS`, and the copied `metadata.json` names `transcript.models` `["ggerganov/whisper.cpp/ggml-large-v3-turbo-q5_0.bin@5359861"]`.
- **Hebrew speech back.** Run `verify.py unreel switch-model hebrew-speech-back -- setup --hebrew-speech-model default`. Exit 0, `{"set": "hebrew_speech_model", ..., "new": "ivrit-ai/whisper-large-v3-turbo-ggml/ggml-model.bin@2130c78e...", ...}`, and the scratch settings file has no `hebrew_speech_model` line.
- **Too big.** Run `verify.py setting screen_model_memory_limit_mb 200`, then `verify.py unreel switch-model too-big -- setup --screen-model datalab-to/surya-ocr-2.5-gguf/surya-2.5.gguf@eb78671ae9af9bdddfac2e25507c55337b6098e2`. Exit 1, stderr starts `datalab-to/surya-ocr-2.5-gguf/surya-2.5.gguf@eb78671ae9af9bdddfac2e25507c55337b6098e2 is 1125 MB, bigger than screen_model_memory_limit_mb, 200 MB, that the screen role runs under`, and the scratch settings file has no `screen_model` line.
- **Hebrew off.** Run `verify.py setting with_hebrew false`, then `verify.py unreel switch-model hebrew-off -- setup --hebrew-speech-model default`. Exit 1, stderr `--hebrew-speech-model needs Hebrew on: add --with-hebrew`.

## Gotchas

- The screen steps need Hebrew set up on the live tools folder: they reuse its linked Surya files and `llama-server`, so the switch downloads nothing. A bare `datalab-to/surya-ocr-2.5-gguf/surya-2.5.gguf` pins the repo's newest commit, another than the default's, and downloads 1.4 GB.
- The scratch tools folder links the live default models at their pinned paths. A live tools folder set up by an unreel before #348 has them by other names: `doctor` names each one missing, and `check.py main`'s setup of a main with #348 fetches them.
- `setup` through `verify.py unreel` never takes `--tailscale`, `--funnel` or their `--no-` forms: they act on the Mac's own launchd services whatever the settings say.
- The forget step is what makes the second read hear the words again: the file's bytes are the same, so it is the same record. `forget` takes the id: the path `media` printed is not the one the record keeps, `/private/var/...`.
