"""Voices cloned from recordings, for kokoro_server.py: Qwen3-TTS speaks, Whisper writes down what
the recording says. Both only load when a game uses a recording."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import soundfile as sf

CLONE_ID = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
WHISPER_ID = "mlx-community/whisper-large-v3-turbo-asr-fp16"
SAMPLE_RATE = 24_000
FRAME = 480  # 20 ms
MAX_SECONDS = 15  # of the recording; more makes every line slower, not better
MIN_SECONDS = 3

model = None


def best_cut(audio: np.ndarray) -> np.ndarray:
    """The up to MAX_SECONDS with the most speech and least silence, cut at pauses."""
    frames = audio[:len(audio) // FRAME * FRAME].reshape(-1, FRAME)
    loud = np.sqrt(np.mean(frames ** 2, axis=1))
    speech = loud > max(np.percentile(loud, 95) * 0.06, 1e-4)

    runs: list[tuple[int, int]] = []
    for i in np.flatnonzero(speech):
        if runs and i - runs[-1][1] < 15:  # pauses under 0.3 s don't count
            runs[-1] = (runs[-1][0], i + 1)
        else:
            runs.append((i, i + 1))
    if not runs:
        raise ValueError("there's no speech in it")

    limit = MAX_SECONDS * SAMPLE_RATE // FRAME
    best = None
    for x in range(len(runs)):
        spoken = 0
        for y in range(x, len(runs)):
            spoken += runs[y][1] - runs[y][0]
            length = runs[y][1] - runs[x][0]
            if length > limit:
                break
            score = spoken - 0.5 * (length - spoken)
            if best is None or score > best[0]:
                best = (score, runs[x][0], runs[y][1])
    if best is None:  # one long run without a pause
        best = (0, runs[0][0], runs[0][0] + limit)
    return audio[max(0, best[1] - 5) * FRAME:(best[2] + 8) * FRAME]


def prepare(source: str, text: str, out: Path) -> dict:
    """Makes out.wav and out.json ({text}) from a recording. `text` is what it says, if known; it's
    only used when the whole recording is."""
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", source, "-f", "f32le", "-ar", str(SAMPLE_RATE),
                          "-ac", "1", "-"], capture_output=True)
    if raw.returncode:
        raise ValueError(f"it can't be read: {raw.stderr.decode(errors='replace').strip()[:200]}")
    audio = np.frombuffer(raw.stdout, dtype=np.float32)
    whole = len(audio) <= MAX_SECONDS * SAMPLE_RATE
    cut = audio if whole and text else best_cut(audio)
    seconds = len(cut) / SAMPLE_RATE
    if seconds < MIN_SECONDS:
        raise ValueError(f"only {seconds:.1f} s of speech, at least {MIN_SECONDS} s are needed")

    wav = out.with_suffix(".wav")
    wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(wav, cut, SAMPLE_RATE, subtype="PCM_16")
    used = text if whole else ""
    if not used:
        import mlx.core as mx
        from mlx_audio.stt import load

        whisper = load(WHISPER_ID)
        used = whisper.generate(str(wav), language="en").text.strip()
        del whisper
        mx.clear_cache()
    if not used:
        raise ValueError("no words were heard in it")
    info = {"text": used, "seconds": round(seconds, 1)}
    out.with_suffix(".json").write_text(json.dumps(info))
    return info


def speak(text: str, ref: Path, speed: float, seed: int) -> np.ndarray:
    global model
    import mlx.core as mx

    if model is None:
        from mlx_audio.tts import load

        model = load(CLONE_ID)
    mx.random.seed(seed)
    parts = [np.asarray(r.audio, dtype=np.float32).reshape(-1) for r in model.generate(
        text=text, ref_audio=str(ref.with_suffix(".wav")), ref_text=json.loads(ref.with_suffix(".json").read_text())["text"],
        lang_code="english", max_tokens=60 + len(text) * 3)]
    mx.clear_cache()
    audio = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
    if speed != 1 and audio.size:
        raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", "1", "-i", "-",
                              "-af", f"atempo={speed}", "-f", "f32le", "-"], input=audio.tobytes(), capture_output=True, check=True)
        audio = np.frombuffer(raw.stdout, dtype=np.float32)
    return audio
