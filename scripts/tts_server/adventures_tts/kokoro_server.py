"""Kokoro TTS server for generate_tts.sh (MLX, on the Mac). Installed in tts/.venv by scripts/setup_tts.sh.

POST /speech {segments: [{text, voice, speed}], seed} -> 24 kHz mono WAV, GET /health, GET /voices.
POST /reference {key, path, text} makes the voice "clone:<key>" from a recording (clone.py).
English voices only. MLX wants one thread, so everything runs in a single worker.
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from . import clone

MODEL_ID = "mlx-community/Kokoro-82M-bf16"
SAMPLE_RATE = 24_000
LANGUAGES = "ab"  # American and British English, the first letter of a voice's name
MAX_CHUNK = 260  # characters per generate call; longer text is split at sentence ends
PAUSE = 0.3  # seconds between segments
LOUDNESS = 0.1  # RMS of the speech; Kokoro's voices differ and are quiet
PEAK = 0.95

REFERENCES = Path(os.environ.get("TTS_REFERENCES", "references"))

worker = ThreadPoolExecutor(1)
app = FastAPI(title="Kokoro TTS")
model = None
voice_names: list[str] = []


def split_text(text: str, limit: int = MAX_CHUNK) -> list[str]:
    """Split at sentence ends so each generate call stays short; never splits a sentence
    unless it alone is longer than `limit` (then at commas/spaces)."""
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return [text] if text else []
    sentences = re.split(r"(?<=[.!?…])\s+", text)
    chunks: list[str] = []
    current = ""
    for s in sentences:
        while len(s) > limit:
            cut = max(s.rfind(", ", 0, limit), s.rfind(" ", 0, limit))
            cut = cut if cut > 0 else limit
            if current:
                chunks.append(current)
                current = ""
            chunks.append(s[:cut + 1].strip())
            s = s[cut + 1:].strip()
        if current and len(current) + 1 + len(s) > limit:
            chunks.append(current)
            current = s
        else:
            current = f"{current} {s}".strip()
    if current:
        chunks.append(current)
    return chunks


class Segment(BaseModel):
    text: str
    voice: str
    speed: float = Field(1.0, ge=0.5, le=2.0)


class SpeechRequest(BaseModel):
    segments: list[Segment] = Field(min_length=1)
    seed: int = 1  # cloned voices only: another one speaks the line a bit differently


class ReferenceRequest(BaseModel):
    key: str = Field(pattern="^[0-9a-f]{24}$")
    path: str
    text: str = ""


def load():
    global model
    if model is None:
        from huggingface_hub import snapshot_download
        from mlx_audio.tts import load as load_model

        warnings.filterwarnings("ignore")
        try:
            folder = snapshot_download(MODEL_ID, local_files_only=True)
        except Exception:  # noqa: BLE001 - not downloaded yet
            folder = snapshot_download(MODEL_ID)
        voice_names[:] = sorted(p.stem for p in Path(folder, "voices").iterdir() if p.stem[0] in LANGUAGES)
        model = load_model(MODEL_ID)
    return model


def kokoro(seg: Segment) -> list[np.ndarray]:
    m = load()
    # "af_heart,af_heart,af_bella" is a mix, averaged by Kokoro.
    unknown = set(seg.voice.split(",")) - set(voice_names)
    if unknown:
        raise ValueError(f"No voice {', '.join(sorted(unknown))}")
    return [np.asarray(r.audio, dtype=np.float32).reshape(-1)
            for chunk in split_text(seg.text)
            for r in m.generate(text=chunk, voice=seg.voice, speed=seg.speed, lang_code=seg.voice[0])]


def cloned(seg: Segment, seed: int) -> list[np.ndarray]:
    ref = REFERENCES / seg.voice.removeprefix("clone:")
    if not ref.with_suffix(".json").exists():
        raise ValueError(f"No reference for {seg.voice}")
    return [clone.speak(chunk, ref, seg.speed, seed) for chunk in split_text(seg.text)]


def speak(segments: list[Segment], seed: int) -> bytes:
    out: list[np.ndarray] = []
    for seg in segments:
        parts = cloned(seg, seed) if seg.voice.startswith("clone:") else kokoro(seg)
        if not parts:
            continue
        audio = np.concatenate(parts)
        loud = audio[np.abs(audio) > 0.01]
        if loud.size:
            gain = LOUDNESS / float(np.sqrt(np.mean(loud ** 2)))
            audio = audio * min(gain, PEAK / float(np.abs(audio).max()))
        if out:
            out.append(np.zeros(int(PAUSE * SAMPLE_RATE), dtype=np.float32))
        out.append(audio)
    if not out:
        raise ValueError("Nothing to say")
    buf = io.BytesIO()
    sf.write(buf, np.concatenate(out), SAMPLE_RATE, format="WAV", subtype="PCM_16")
    return buf.getvalue()


async def run_in_worker(fn, *args):
    return await asyncio.get_running_loop().run_in_executor(worker, fn, *args)


@app.get("/health")
async def health() -> dict:
    return {"ok": True, "model": MODEL_ID}


@app.get("/voices")
async def voices() -> list[str]:
    await run_in_worker(load)
    return voice_names


@app.post("/speech")
async def speech(req: SpeechRequest) -> Response:
    try:
        return Response(await run_in_worker(speak, req.segments, req.seed), media_type="audio/wav")
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@app.post("/reference")
async def reference(req: ReferenceRequest) -> dict:
    try:
        return await run_in_worker(clone.prepare, req.path, req.text, REFERENCES / req.key)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


def run() -> None:
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("TTS_PORT", "8191")), access_log=False)


if __name__ == "__main__":
    run()
