# Spoken dialogue (`generate_tts.sh`)

Makes an audio clip for each line of dialogue and adds the clips to the game folder. Ren'Py's own
voice channel plays them, so the iOS app isn't involved. Runs on an Apple Silicon Mac; nothing is
sent online. What to install first is in [AGENTS.md](AGENTS.md#spoken-dialogue-generate_ttssh).

## Use

```sh
./generate_tts.sh --yaml               # add every game's characters to tts/voices.yaml
open tts/voices.yaml                   # choose voices; save before running anything else
./generate_tts.sh --voices "Game"      # samples: .cache/tts/<Game>/samples and .cache/tts/all-voices
./generate_tts.sh "Game"               # make the clips and add them (no name: every game in games/)
./install.sh                           # or scripts/push_games.sh "Game"
./generate_tts.sh --inject "Game"      # add the clips made so far
./generate_tts.sh --remove "Game"      # take them out again (on the Mac only)
```

Ctrl-C loses nothing: finished clips are reused. For long runs use `caffeinate -i ./generate_tts.sh`.
Everything shown is also added to `generate_tts.log` in the current folder; send that when it fails.

## Voices

`tts/voices.yaml` has a part per game. The help at its top lists all 28 voices and how to mix them;
it's rewritten on every run, and everything below it is kept.

```yaml
HelloWorld:
  voices:
    Eileen: af_heart                        # a Kokoro voice
    Nora: af_heart 70% + af_bella 30% 0.9   # a mix, slower
    Marcus: a.wav                           # cloned from tts/voices/a.wav (.wav or .mp3)
  vars:
    answer: 55                              # what [answer] is spoken as
  lines:
    start_b35de87c: Say this instead.
```

- New characters get a guess: women's or men's voices by words in the name ("Mom", "King"), else by
  she/he in lines that mention them, else arbitrary and marked `no evidence, please check`. Whoever
  says the most picks first, among the voices the fewest others have.
- "Anna (thinking)" speaks as Anna. `*actions*` are read by the narrator.
- Recordings are cloned with Qwen3-TTS, from the best 15 seconds, which Whisper writes down. They take
  about 20 times longer than Kokoro, so use them for a few characters. Only use voices you may use.

## How it works

```mermaid
flowchart TD
    A["games/Game"] --> B["Clone in .cache/tts/Game/work"]
    B --> C["tts_extract.py: load it in the Ren'Py SDK<br/>line id, speaker, text"]
    C --> D["Strip tags, fill in variables"]
    D --> E["Voices from tts/voices.yaml"]
    E --> F{"Clip already made?"}
    F -- no --> G["scripts/tts_server: Kokoro, or Qwen3-TTS for recordings"]
    G --> H["Opus clip in .cache/tts/Game/clips"]
    F -- yes --> I
    H --> I["Add to games/Game/game:<br/>zz_tts_voice.rpy, tts_voice/"]
    I --> J["Load the game again: every clip found?"]
```

| Path | What |
|---|---|
| `generate_tts.sh` | Entry point |
| `scripts/tts_generate.py` | Text, voices, clips, injecting |
| `scripts/tts_extract.py` | Reads a game's dialogue with the SDK's Python |
| `scripts/zz_tts_voice.rpy` | The voice hook that's added to games |
| `scripts/tts_server/`, `scripts/setup_tts.sh` | Speech server, and downloading what it needs |
| `tts/` | Git-ignored: `.venv`, `voices.yaml`, recordings in `voices/` |
| `.cache/tts/` | Git-ignored: clips, samples, logs, `<Game>/skipped.txt` |

A clip is named by a hash of its voice, speed and text (and the recording's content), so only what
changed is remade. A game's own voices come first.

## Limits

- English games only; others are refused. A game that starts in a translation stays silent until its
  original language is selected.
- Silent: menu questions, choice buttons, and text only known while playing. A name the player typed is
  spoken as the default name.
- `games/sync.sh --delete` removes the clips from a game; running `generate_tts.sh` puts them back.
- Clips that were replaced or removed stay on the phone, unused, until the game is deleted there.
- Reading a game runs its own Python, in the clone.
- Not tried yet: making the clips of a game with more than about 700.
