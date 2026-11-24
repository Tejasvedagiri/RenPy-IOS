#!/bin/bash
# Speaks the dialogue of the Ren'Py games in games/ (Kokoro, see scripts/tts_server/) and injects the
# clips into the game folders. The iOS app isn't changed: Ren'Py plays the clips itself.
#
#   ./generate_tts.sh                    # every game in games/
#   ./generate_tts.sh HelloWorld         # these game folders
#   ./generate_tts.sh --yaml             # only write tts/voices.yaml, to fill in each game's voices
#   ./generate_tts.sh --yaml GameA GameB # the same, only adding these games to it
#   ./generate_tts.sh --voices Game      # the same, plus a sample clip per speaker and of every voice
#   ./generate_tts.sh --inject Game      # inject the clips made so far, without making new ones
#   ./generate_tts.sh --remove Game      # take the clips and the script out of the game again
#
# Stop it any time: finished clips are kept in .cache/tts and reused. Then copy the game to
# the phone with scripts/push_games.sh Game.
#
# Everything shown is also added to generate_tts.log in the current folder, with the end of the
# speech server's and Ren'Py's own logs when something fails.

set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"

if [ ! -d "$ROOT/.cache/renpy-8.6.2-sdk" ]; then
    echo "The Ren'Py SDK is missing: run scripts/setup.sh first." >&2
    exit 1
fi

"$ROOT/scripts/setup_tts.sh"

LOG="$PWD/generate_tts.log"
printf '\n===== %s  generate_tts.sh %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"
echo "==> Log: $LOG"

# tee -i outlives Ctrl-C, so the last lines get written too.
exec > >(tee -i -a "$LOG") 2>&1
export PYTHONUNBUFFERED=1
exec "$ROOT/tts/.venv/bin/python" "$ROOT/scripts/tts_generate.py" "$@"
