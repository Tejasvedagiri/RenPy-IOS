#!/bin/bash
# Downloads what ./generate_tts.sh needs to speak. The speech server's code is in scripts/tts_server/;
# tts/ is git-ignored and only holds its Python packages (tts/.venv) and your tts/voices.yaml and
# tts/voices/, which are never touched. Safe to run more than once.
#
#   scripts/setup_tts.sh            # Python packages (generate_tts.sh runs this itself)
#   scripts/setup_tts.sh --models   # also download the Kokoro voices (they otherwise download on first use)
#   scripts/setup_tts.sh --clone    # also download what recordings need: Qwen3-TTS and Whisper

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/scripts/tts_server"
TTS="$ROOT/tts"

MODELS=()
for arg in "$@"; do
    case "$arg" in
        --models) MODELS+=(mlx-community/Kokoro-82M-bf16) ;;
        --clone) MODELS+=(mlx-community/Kokoro-82M-bf16 mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16 mlx-community/whisper-large-v3-turbo-asr-fp16) ;;
        *) echo "Unknown option: $arg" >&2; exit 1 ;;
    esac
done

if [ "$(uname -sm)" != "Darwin arm64" ]; then
    echo "The speech models need a Mac with Apple Silicon." >&2
    exit 1
fi
for tool in uv ffmpeg; do
    if ! command -v "$tool" >/dev/null; then
        echo "$tool is needed: brew install $tool" >&2
        exit 1
    fi
done
# espeak-ng keeps its data path in a 160 character buffer and fails silently beyond it.
ESPEAK="$TTS/.venv/lib/python3.12/site-packages/espeakng_loader/espeak-ng-data/phontab"
if [ "${#ESPEAK}" -ge 160 ]; then
    echo "This folder's path is too long for espeak-ng, move the repo: $ROOT" >&2
    exit 1
fi

mkdir -p "$TTS/voices"
UV_PROJECT_ENVIRONMENT="$TTS/.venv" uv sync -q --frozen --python 3.12 --project "$SRC"

if [ ${#MODELS[@]} -gt 0 ]; then
    for model in "${MODELS[@]}"; do
        echo "==> Downloading $model"
        "$TTS/.venv/bin/python" -c 'import sys; from huggingface_hub import snapshot_download; print(snapshot_download(sys.argv[1]))' "$model"
    done
fi
