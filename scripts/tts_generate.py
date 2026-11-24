#!/usr/bin/env python3
"""
Speaks a game's dialogue and injects the clips into its folder. Run by ./generate_tts.sh,
which has the usage.

For each game: clone it, read its dialogue with the Ren'Py SDK (tts_extract.py), give every
speaker a voice (tts/voices.yaml), make the missing clips with scripts/tts_server/, and add
game/zz_tts_voice.rpy and game/tts_voice/ to the game. Nothing else in the game is touched.
"""

import argparse
import collections
import concurrent.futures
import hashlib
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.comments import CommentedMap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAMES = os.path.join(ROOT, "games")
CACHE = os.path.join(ROOT, ".cache", "tts")
SDK = os.path.join(ROOT, ".cache", "renpy-8.6.2-sdk")
VOICES = os.path.join(ROOT, "tts", "voices.yaml")
RECORDINGS = os.path.join(ROOT, "tts", "voices")
REFERENCES = os.path.join(CACHE, "references")
HOOK = os.path.join(ROOT, "scripts", "zz_tts_voice.rpy")
HOOK_NAME = "zz_tts_voice.rpy"
CLIPS_NAME = "tts_voice"
HOOK_MARK = "# Added by generate_tts.sh"
CLIP_FILE = re.compile(r"[0-9a-f]{24}\.opus$")

PORT = 8191
WORKERS = 4
SAMPLE_TEXT = "Hello. It's nice to finally talk with you. Let me tell you what happened today, from the start."
EXTRACT_TIMEOUT = 600
ENGINE = "kokoro-82m-v1.0"  # part of the clips' names

CLONE_ENGINE = "qwen3-tts-1.7b-1"  # part of the names of cloned voices

# Kokoro's better English voices: a/b = American/British, f/m = female/male.
NARRATOR = "narrator"
NARRATOR_VOICE = "af_heart"
FEMALE = ["af_bella", "bf_emma", "af_sarah", "af_kore", "af_aoede", "af_nova", "bf_isabella", "af_alloy"]
MALE = ["am_michael", "am_fenrir", "am_puck", "bm_george", "bm_fable", "am_echo", "am_eric", "am_liam"]

SHE = re.compile(r"\b(she|her|hers|herself)\b", re.I)
HE = re.compile(r"\b(he|him|his|himself)\b", re.I)
SHE_NAMES = re.compile(r"\b(mom|mum|mother|mama|sister|aunt|grandma|grandmother|daughter|wife|girl|woman|lady|girlfriend|"
                       r"waitress|queen|princess|mrs|ms|miss)\b", re.I)
HE_NAMES = re.compile(r"\b(dad|father|papa|brother|uncle|grandpa|grandfather|son|husband|boy|man|guy|boyfriend|waiter|"
                      r"king|prince|mr|sir)\b", re.I)


ENGLISH = re.compile(r"\b(the|and|you|is|it|to|of|that|what|are|this|with|have|was|for|not|my|your)\b", re.I)


class TTSError(Exception):
    pass


def game_dir(name):
    """
    The folder a game's scripts are in, found like the app does (RPResolveBaseDir in main.m).
    """

    def is_base(path):
        if os.path.isdir(os.path.join(path, "game")):
            return True
        return any(f.lower().endswith((".rpy", ".rpyc", ".rpa")) for f in os.listdir(path))

    def autorun(path):
        return os.path.join(path, "Contents", "Resources", "autorun")

    root = os.path.join(GAMES, name)
    if not os.path.isdir(root):
        raise TTSError(f"No such game folder: {root}")

    candidates = [root]
    if not is_base(root):
        candidates = [autorun(root)] if root.lower().endswith(".app") else []
        for child in sorted(os.listdir(root)):
            path = os.path.join(root, child)
            if not child.startswith(".") and os.path.isdir(path):
                candidates.append(path)
                if child.lower().endswith(".app"):
                    candidates.append(autorun(path))

    for base in candidates:
        if os.path.isdir(base) and is_base(base):
            game = os.path.join(base, "game")
            return game if os.path.isdir(game) else base

    raise TTSError(f"{name} has no Ren'Py game in it")


def write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def log_tail(path, count=25):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f"--- end of {path}:\n" + "".join(f.readlines()[-count:]).rstrip()
    except OSError:
        return f"--- no {path}"


def run_sdk(mode, name):
    """
    Runs tts_extract.py on a fresh clone of the game (APFS clones take no space).
    """

    cache = os.path.join(CACHE, name)
    work = os.path.join(cache, "work")
    out = os.path.join(cache, mode + ".json")
    log = os.path.join(cache, mode + ".log")

    if os.path.isdir(work):
        shutil.rmtree(work)
    if os.path.exists(out):
        os.unlink(out)
    os.makedirs(work)
    subprocess.run(["cp", "-cR", game_dir(name), os.path.join(work, "game")], check=True)

    python = os.path.join(SDK, "lib", "py3-mac-universal", "python")
    cmd = [
        python, os.path.join(ROOT, "scripts", "tts_extract.py"), SDK, os.path.join(ROOT, "ios", "overlay"),
        mode, work, os.path.join(cache, "saves"), out,
    ]
    env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")

    try:
        with open(log, "w") as f:
            subprocess.run(cmd, env=env, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           timeout=EXTRACT_TIMEOUT)
    except subprocess.TimeoutExpired:
        pass
    finally:
        shutil.rmtree(work)

    if not os.path.exists(out):
        raise TTSError(f"Ren'Py couldn't load {name}\n{log_tail(log)}")

    with open(out, encoding="utf-8") as f:
        return json.load(f)


def fill_variables(text, variables):
    """
    Text with [name] replaced, or None when a value isn't known.
    """

    missing = []

    def value(m):
        expr = re.sub(r"!\w+$", "", m.group(1))
        if expr not in variables:
            missing.append(expr)
            return ""
        return str(variables[expr])

    text = text.replace("[[", "\0")
    # A value can hold another [name].
    for _ in range(3):
        text = re.sub(r"\[([^\[\]]*)\]", value, text)
    return None if missing else text.replace("\0", "[")


def unknown_variables(text, variables):
    exprs = re.findall(r"\[([^\[\]]*)\]", text.replace("[[", ""))
    return {e for e in (re.sub(r"!\w+$", "", e) for e in exprs) if e and e not in variables}


def strip_tags(text):
    text = re.sub(r"\{(alt|rt|art)\}.*?\{/\1\}", "", text)
    text = text.replace("{{", "\0")
    text = re.sub(r"\{(p|w|nw|vspace|space|fast|done)(=[^}]*)?\}", " ", text)
    text = re.sub(r"\{[^}]*\}", "", text).replace("\0", "{")
    return re.sub(r"\s+", " ", text.replace("%%", "%")).strip()


def segments(text):
    """
    The parts of a line: (text, whether it's an *action*, which the narrator reads).
    """

    rv = []
    for i, part in enumerate(re.split(r"\*([^*]+)\*", text)):
        part = part.strip()
        if re.search(r"\w", part):
            rv.append((part, bool(i % 2)))
    return rv


def english(lines):
    """
    Whether the dialogue reads like English: about a third of its words are these, hardly any elsewhere.
    """

    text = " ".join(strip_tags(l["text"]) for l in lines)
    words = len(re.findall(r"\w+", text))
    return not words or len(ENGLISH.findall(text)) / words > 0.08


def guess_voices(speaker, lines):
    """
    The voices a speaker nobody has chosen one for could have: (voices, why). Female or male by the
    words in the name, else by she/he in other speakers' lines that mention it.
    """

    she, he = bool(SHE_NAMES.search(speaker)), bool(HE_NAMES.search(speaker))
    if she != he:
        why = "name"
    else:
        word = re.compile(r"\b" + re.escape(speaker) + r"\b", re.I)
        shes = hes = 0
        for line in lines:
            if line["speaker"] != speaker and word.search(line["text"]):
                s, h = bool(SHE.search(line["text"])), bool(HE.search(line["text"]))
                shes += s and not h
                hes += h and not s
        she, he = shes >= 3 and shes >= 2 * hes, hes >= 3 and hes >= 2 * shes
        why = f"{shes} lines with she, {hes} with he"

    if she:
        return FEMALE, why
    if he:
        return MALE, why
    return [v for pair in zip(FEMALE, MALE) for v in pair], "no evidence, please check"


# The top of voices.yaml, rewritten on every run. Everything below it is the user's.
HELP_START = "# ===== HELP (rewritten by generate_tts.sh, put your own notes below it) ====="
HELP_END = "# ===== END OF HELP ====="
HELP = """
HOW TO USE
  ./generate_tts.sh --yaml            add games and characters that aren't here yet, your edits are kept
  ./generate_tts.sh --voices "Game"   samples: every voice in .cache/tts/all-voices,
                                      each character in .cache/tts/<game>/samples
  ./generate_tts.sh "Game"            make the clips (only what changed) and add them to the game
  Save this file before running any of them.

  HelloWorld:                  the game's folder in games/
    voices:
      Eileen: af_heart         character: voice
    vars:
      answer: 55               what [answer] is spoken as; empty = lines with it stay silent
    lines:
      start_b35de87c: Hi!      say this instead of that line's text; the ids are in
                               .cache/tts/<game>/extract.json and skipped.txt

WRITING A VOICE
  Eileen: af_heart                             one voice
  Eileen: af_heart 0.9                         slower (0.5 to 2, 1 is normal)
  Eileen: af_heart + af_bella                  a mix, half of each
  Eileen: af_heart 70% + af_bella 30%          a mix with more of one
  Eileen: af_heart 50% + af_sky 30% + bf_emma 20%  up to 4 voices, adding up to 100%
  Eileen: af_heart 70% + af_bella 30% 0.9      a mix, slower: the speed always goes last
  Eileen: marcus.wav                           the voice in a recording: a .wav or .mp3 in tts/voices/
  Eileen: marcus.wav 0.9                       the same, slower
  Eileen:                                      empty: the script picks one

RECORDINGS
  - Put one person speaking clearly, without music or noise, in tts/voices/. 5 to 15 seconds is
    enough; from a longer one the best 15 seconds are used.
  - What it says is written down automatically (the script shows it). If that's wrong, give a recording
    of up to 15 seconds and put its exact words in a .txt next to it (marcus.wav -> marcus.txt).
  - Cloned voices take about 20 times longer to make than the others, and can't be mixed.
  - Use your own voice, or one you have permission for.

MIXING TIPS
  - The first voice decides the accent: af_heart + bf_emma reads with American pronunciation,
    bf_emma + af_heart with British.
  - Mixes give you new voices when a game has more characters than there are good voices.
  - Start from a good voice (70%) and flavor it with another (30%).
  - Mixing a woman and a man gives something in between: af_heart 60% + am_puck 40%.
  - The narrator also reads *actions* in every character's lines.

AVAILABLE VOICES (English; grade = Kokoro's own quality rating, A is best)
  American women   af_heart A     af_bella A-    af_nicole B-   af_aoede C+    af_kore C+     af_sarah C+
                   af_alloy C     af_nova C      af_sky C-      af_jessica D   af_river D
  American men     am_fenrir C+   am_michael C+  am_puck C+     am_echo D      am_eric D      am_liam D
                   am_onyx D      am_santa D-    am_adam F+
  British women    bf_emma B-     bf_isabella C  bf_alice D     bf_lily D
  British men      bm_fable C     bm_george C    bm_lewis D+    bm_daniel D
"""
ALL_VOICES = set(re.findall(r"\b[ab][fm]_[a-z]+\b", HELP[HELP.index("AVAILABLE"):]))


def split_help(text):
    """
    What's in voices.yaml without the help.
    """

    start, end = text.find(HELP_START), text.find(HELP_END)
    if 0 <= start < end:
        return text[:start] + text[end + len(HELP_END):].lstrip("\n")
    return text


def with_help(text):
    lines = "\n".join(("# " + line).rstrip() for line in HELP.strip("\n").split("\n"))
    return f"{HELP_START}\n#\n{lines}\n#\n{HELP_END}\n\n{text}"


def section(doc, name):
    if not isinstance(doc.get(name), dict):
        if doc.get(name) is not None:
            raise TTSError(f"{name}: needs \"name: value\" lines below it")
        doc[name] = CommentedMap()
    return doc[name]


recordings = {}  # "clone:<key>" -> the recording's path and, if it has a .txt, what it says


def recording(name):
    """
    The voice of a recording in tts/voices/. Its key changes with the file, so the lines are remade.
    """

    path = os.path.join(RECORDINGS, name)
    if os.path.basename(name) != name or not os.path.isfile(path):
        have = sorted(f for f in os.listdir(RECORDINGS) if f.lower().endswith((".wav", ".mp3"))) if os.path.isdir(RECORDINGS) else []
        raise TTSError(f"there's no {name} in tts/voices/ (there: {', '.join(have) or 'nothing'})")

    said = ""
    if os.path.exists(os.path.splitext(path)[0] + ".txt"):
        with open(os.path.splitext(path)[0] + ".txt", encoding="utf-8") as f:
            said = " ".join(f.read().split())
    digest = hashlib.sha256(f"{CLONE_ENGINE}\n{said}\n".encode())
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    voice = "clone:" + digest.hexdigest()[:24]
    recordings[voice] = (path, said)
    return voice


def prepare_recordings(server, voices):
    """
    Cuts and writes down the recordings these voices need, once per recording.
    """

    for voice in sorted(v for v in set(voices) if v.startswith("clone:")):
        key = voice[len("clone:"):]
        if os.path.exists(os.path.join(REFERENCES, key + ".json")):
            continue
        path, said = recordings[voice]
        try:
            info = json.loads(server.post("/reference", {"key": key, "path": path, "text": said}))
        except TTSError as e:
            raise TTSError(f"{path}: {e}")
        print(f"    {os.path.basename(path)}: using {info['seconds']} s of it, which say: {info['text']}")


def parse_voice(value):
    """
    "af_heart", "af_heart 0.9", "af_heart 70% + af_bella 30% 0.9": the voice and its speed. A mix is
    written like Kokoro takes it, an average: af_heart,af_heart,af_bella is two thirds af_heart.
    """

    text = str(value).strip()
    speed = 1.0
    m = re.fullmatch(r"(.*\S)\s+(\d*\.?\d+)", text)
    if m:
        text, speed = m.group(1), float(m.group(2))
    if not 0.5 <= speed <= 2:
        raise TTSError(f"{value!r}: the speed goes from 0.5 to 2")

    if text.lower().endswith((".wav", ".mp3")):
        return {"voice": recording(text), "speed": speed}

    names, weights = [], []
    for part in text.split("+"):
        m = re.fullmatch(r"([a-z]+_[a-z]+)(?:\s+(\d+)\s*%)?", part.strip())
        if not m:
            raise TTSError(f"{value!r} isn't a voice or a mix, see the top of the file")
        if m.group(1) not in ALL_VOICES:
            raise TTSError(f"{value!r}: there's no voice {m.group(1)}, see the top of the file")
        names.append(m.group(1))
        weights.append(m.group(2) and int(m.group(2)))

    if len(names) > 4 or len(set(names)) < len(names):
        raise TTSError(f"{value!r}: a mix has up to 4 different voices")
    if all(w is None for w in weights):
        weights = [1] * len(names)
    elif len(names) == 1:
        raise TTSError(f"{value!r}: a percentage needs a second voice")
    elif None in weights or 0 in weights or sum(weights) != 100:
        raise TTSError(f"{value!r}: the percentages must add up to 100")

    div = math.gcd(*weights)
    voice = ",".join(name for name, w in zip(names, weights) for _ in range(w // div))
    return {"voice": voice, "speed": speed}


def load_voices(name, data):
    """
    The game's part of tts/voices.yaml. Missing speakers and variables are added; what's in it is kept.
    Returns the voice of each speaker, the variables, the replaced lines, the unsure speakers and the path.
    """

    path = VOICES
    yaml = YAML()
    yaml.width = 10000
    current = ""
    try:
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                current = f.read()
        body = split_help(current)
        doc = yaml.load(body)
        if doc is None:
            doc = CommentedMap()
        if not isinstance(doc, dict):
            raise TTSError("it needs game folders with voices, vars and lines below them")
        # A folder called 1 is a number in YAML.
        key = next((k for k in doc if str(k) == name), name)
        changed = key not in doc
        game = section(doc, key)
        speakers, variables, replaced = [section(game, n) for n in ("voices", "vars", "lines")]

        filled = {str(k): v for k, v in variables.items() if v is not None and str(v).strip()}
        known = dict(data["vars"], **filled)
        missing = collections.Counter()
        for line in data["lines"]:
            speaker = NARRATOR
            if line["name"]:
                # A name made of unknown variables still identifies the speaker.
                full = fill_variables(line["name"], known)
                speaker = strip_tags(full if full is not None else line["name"])
                # "Anna (thinking)" is Anna.
                speaker = re.sub(r"\s*\([^()]*\)$", "", speaker) or NARRATOR
            line["speaker"] = speaker
            if line["id"] not in replaced:
                missing.update(unknown_variables(line["text"], known))

        said = collections.Counter(l["speaker"] for l in data["lines"])
        order = sorted(said, key=lambda sp: (sp != NARRATOR, -said[sp], sp))
        chosen = {}
        have = {str(k): v for k, v in speakers.items()}
        for speaker, value in have.items():
            if value is not None and str(value).strip():
                try:
                    chosen[speaker] = parse_voice(value)
                except TTSError as e:
                    raise TTSError(f"{name}: {speaker}: {e}")

        # Whoever says the most chooses first, among the voices the fewest others have.
        unsure = []
        for speaker in order:
            if speaker in chosen:
                continue
            if speaker == NARRATOR:
                voice, why = NARRATOR_VOICE, "default"
            else:
                used = collections.Counter(v for c in chosen.values() for v in set(c["voice"].split(",")))
                pool, why = guess_voices(speaker, data["lines"])
                voice = min(pool, key=lambda v: used[v])
            chosen[speaker] = {"voice": voice, "speed": 1.0}
            if why.startswith("no evidence"):
                unsure.append(speaker)
            if speaker not in have:
                example = next((strip_tags(l["text"]) for l in data["lines"] if l["speaker"] == speaker), "")
                speakers[speaker] = voice
                speakers.yaml_add_eol_comment(f"{said[speaker]} lines, guess: {why}. {example[:60]}", key=speaker)
                changed = True

        for expr, count in missing.most_common():
            if expr not in variables:
                variables[expr] = None
                variables.yaml_add_eol_comment(f"in {count} lines", key=expr)
                changed = True
    except (TTSError, YAMLError) as e:
        raise TTSError(f"{path}: {e}")

    if changed:
        for n in ("voices", "vars", "lines"):
            if not game[n]:
                game[n] = None  # an empty "lines:" is easier to fill in than "lines: {}"
        out = io.StringIO()
        yaml.dump(doc, out)
        body = out.getvalue()
    if with_help(body) != current:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.write(with_help(body))
        os.replace(path + ".tmp", path)

    replaced = {str(k): str(v) for k, v in replaced.items() if v is not None and str(v).strip()}
    return {"voices": chosen, "lines": replaced, "unsure": unsure}, known, path


def plan_clips(data, voices, variables):
    """
    The clip of each line: ({line id: clip}, [skipped lines]).
    """

    clips = {}
    skipped = []

    for line in data["lines"]:
        if line["voiced"]:
            skipped.append((line, "the game has its own voice"))
            continue

        text = voices["lines"].get(line["id"])
        if text is None:
            text = fill_variables(line["text"], variables)
            if text is None:
                skipped.append((line, "unknown variable"))
                continue
        segs = segments(strip_tags(text))
        if not segs:
            skipped.append((line, "nothing to say"))
            continue

        entry = voices["voices"][line["speaker"]]
        narrator = voices["voices"].get(NARRATOR) or parse_voice(NARRATOR_VOICE)
        parts = []
        for part, action in segs:
            by = narrator if action else entry
            parts.append({"text": part, "voice": by["voice"], "speed": by["speed"]})
        key = hashlib.sha256(json.dumps([ENGINE, parts]).encode()).hexdigest()[:24]
        clips[line["id"]] = {"file": key + ".opus", "segments": parts}

    return clips, skipped


class Server:
    """
    The Kokoro server in scripts/tts_server/, started on first use, restarted if it crashes, stopped at the end.
    """

    def __init__(self):
        self.url = f"http://127.0.0.1:{PORT}"
        self.lock = threading.Lock()
        self.process = None
        self.ready = False
        self.log = os.path.join(CACHE, "server.log")

    def health(self):
        try:
            with urllib.request.urlopen(self.url + "/health", timeout=5) as r:
                return "Kokoro" in json.load(r).get("model", "")
        except (OSError, ValueError):
            return False

    def start(self):
        if self.process is not None and self.process.poll() is not None:
            # It crashed: start it again.
            print(f"    The speech server stopped (exit code {self.process.returncode})\n{log_tail(self.log)}")
            self.process = None
            self.ready = False
        if self.ready or self.health():
            self.ready = True
            return

        print("==> Starting the speech server")
        env = dict(os.environ, TTS_PORT=str(PORT), TTS_REFERENCES=REFERENCES)
        with open(self.log, "w") as f:
            self.process = subprocess.Popen([os.path.join(ROOT, "tts", ".venv", "bin", "kokoro-tts")],
                                            env=env, stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(300):
            if self.process.poll() is not None:
                break
            if self.health():
                self.ready = True
                return
            time.sleep(1)
        self.stop()
        raise TTSError(f"The speech server didn't start\n{log_tail(self.log)}")

    def stop(self):
        if self.process is not None and self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(20)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
        self.process = None

    def post(self, path, body=None):
        with self.lock:
            self.start()
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.url + path, data, {"content-type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=300) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise TTSError(f"{path}: {e.code} {e.read().decode(errors='replace')[:300]}")
        except OSError as e:
            raise TTSError(f"{path}: {e}")


def opus_seconds(path):
    """
    How long a clip is when decoded, 0 if it doesn't decode.
    """

    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "s16le", "-ar", "24000", "-ac", "1", "-"],
                       capture_output=True)
    return 0 if r.returncode or r.stderr else len(r.stdout) / 48000


def make_clip(server, clip, path):
    letters = sum(len(s["text"]) for s in clip["segments"])
    wav, tmp = path + ".wav", path + ".tmp.opus"

    try:
        # Cloned voices sometimes babble on or stop at once; another seed usually fixes it.
        cloned = any(s["voice"].startswith("clone:") for s in clip["segments"])
        for seed in range(1, 4 if cloned else 2):
            audio = server.post("/speech", {"segments": clip["segments"], "seed": seed})
            with open(wav, "wb") as f:
                f.write(audio)
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", wav, "-c:a", "libopus", "-b:a", "32k", tmp], check=True)
            seconds = opus_seconds(tmp)
            if 0.2 < seconds < (4 + letters * 0.16 if cloned else 6 + letters * 0.3):
                os.replace(tmp, path)
                return seconds
        raise TTSError(f"bad audio ({seconds:.1f} s for {letters} characters)")
    finally:
        for fn in (wav, tmp):
            if os.path.exists(fn):
                os.unlink(fn)


def generate(server, clips, folder):
    """
    Makes the clips that aren't in `folder` yet. Returns how many couldn't be made.
    """

    todo = {}
    for clip in clips.values():
        if not os.path.exists(os.path.join(folder, clip["file"])):
            todo[clip["file"]] = clip

    total = len({c["file"] for c in clips.values()})
    print(f"    {total} clips, {total - len(todo)} already made, {len(todo)} to make")

    prepare_recordings(server, (s["voice"] for c in todo.values() for s in c["segments"]))

    # The server speaks one clip at a time; the threads keep it busy while others are encoded.
    failed = in_a_row = 0
    started = time.time()
    pool = concurrent.futures.ThreadPoolExecutor(WORKERS)
    try:
        jobs = {pool.submit(make_clip, server, c, os.path.join(folder, c["file"])): c for c in todo.values()}
        for i, job in enumerate(concurrent.futures.as_completed(jobs), 1):
            text = " ".join(s["text"] for s in jobs[job]["segments"])
            try:
                seconds = job.result()
            except (TTSError, subprocess.CalledProcessError) as e:
                failed += 1
                in_a_row += 1
                print(f"    Failed: {text[:60]}: {e}", file=sys.stderr)
                if in_a_row == 20:
                    raise TTSError("20 clips failed in a row, stopping this game\n" + log_tail(server.log))
                continue
            in_a_row = 0
            left = (time.time() - started) / i * (len(todo) - i) / 60
            print(f"    [{i}/{len(todo)}, {left:.0f} min left] {seconds:.1f} s: {text[:60]}", flush=True)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return failed


def make_samples(server, data, voices, speakers, cache):
    """
    One of each speaker's own lines in their voice, and every voice there is to choose from.
    """

    samples = os.path.join(cache, "samples")
    catalog = os.path.join(CACHE, "all-voices")
    shutil.rmtree(samples, ignore_errors=True)
    os.makedirs(samples)
    os.makedirs(catalog, exist_ok=True)

    def save(path, text, voice, speed=1.0):
        audio = server.post("/speech", {"segments": [{"text": text, "voice": voice, "speed": speed}]})
        with open(path, "wb") as f:
            f.write(audio)

    for voice in json.loads(server.post("/voices")):
        path = os.path.join(catalog, voice + ".wav")
        if not os.path.exists(path):
            save(path, SAMPLE_TEXT, voice)

    prepare_recordings(server, (voices["voices"][sp]["voice"] for sp in speakers))
    for speaker in sorted(speakers):
        texts = [strip_tags(l["text"]) for l in data["lines"] if l["speaker"] == speaker and "[" not in l["text"]]
        texts = [t for t in texts if len(t) <= 160 and re.search(r"\w", t)]
        entry = voices["voices"][speaker]
        save(os.path.join(samples, re.sub(r"[^\w. -]", "_", speaker) + ".wav"),
             max(texts, key=len, default=SAMPLE_TEXT).replace("*", ""), entry["voice"], entry["speed"])

    return samples, catalog


def check_ours(game):
    """
    Refuses to touch files with our names that we didn't make.
    """

    hook = os.path.join(game, HOOK_NAME)
    ours = False
    if os.path.exists(hook):
        with open(hook, encoding="utf-8", errors="replace") as f:
            ours = f.read().startswith(HOOK_MARK)
        if not ours:
            raise TTSError(f"{hook} isn't from generate_tts.sh, leaving it alone")

    folder = os.path.join(game, CLIPS_NAME)
    if os.path.isdir(folder) and not ours and any(not CLIP_FILE.match(f) for f in os.listdir(folder)):
        raise TTSError(f"{folder} isn't from generate_tts.sh, leaving it alone")


def inject(name, clips, folder):
    game = game_dir(name)
    check_ours(game)

    made = {tid: c["file"] for tid, c in clips.items() if os.path.exists(os.path.join(folder, c["file"]))}
    if not made:
        raise TTSError(f"No clips for {name} yet, nothing to inject")

    target = os.path.join(game, CLIPS_NAME)
    os.makedirs(target, exist_ok=True)
    for fn in set(made.values()):
        dst = os.path.join(target, fn)
        if not os.path.exists(dst):
            # A temporary name, so a stopped copy is never taken for a finished one.
            shutil.copy2(os.path.join(folder, fn), dst + ".tmp")
            os.replace(dst + ".tmp", dst)

    # Unchanged files keep their times, so push_games.sh skips them.
    map_path = os.path.join(target, "map.json")
    new = json.dumps(made, sort_keys=True, indent=0)
    old = None
    if os.path.exists(map_path):
        with open(map_path, encoding="utf-8") as f:
            old = f.read()
    if new != old:
        with open(map_path, "w", encoding="utf-8") as f:
            f.write(new)

    hook = os.path.join(game, HOOK_NAME)
    with open(HOOK, encoding="utf-8") as f:
        source = f.read()
    current = None
    if os.path.exists(hook):
        with open(hook, encoding="utf-8") as f:
            current = f.read()
    if current != source:
        with open(hook, "w", encoding="utf-8") as f:
            f.write(source)

    # Clips of lines or voices that have changed.
    for fn in os.listdir(target):
        if CLIP_FILE.match(fn) and fn not in made.values():
            os.unlink(os.path.join(target, fn))

    return len(made)


def remove(name):
    game = game_dir(name)
    check_ours(game)

    count = 0
    for fn in (HOOK_NAME, HOOK_NAME + "c"):
        path = os.path.join(game, fn)
        if os.path.exists(path):
            os.unlink(path)
            count += 1

    target = os.path.join(game, CLIPS_NAME)
    if os.path.isdir(target):
        for fn in os.listdir(target):
            if CLIP_FILE.match(fn) or fn == "map.json" or fn.endswith(".opus.tmp"):
                os.unlink(os.path.join(target, fn))
                count += 1
        if not os.listdir(target):
            os.rmdir(target)

    print(f"==> {name}: removed {count} files (a copy on the phone keeps its own)")


def process(server, name, args):
    print(f"==> {name}")
    cache = os.path.join(CACHE, name)
    folder = os.path.join(cache, "clips")
    os.makedirs(folder, exist_ok=True)

    data = run_sdk("extract", name)
    if not data["lines"]:
        raise TTSError(f"{name} has no dialogue Ren'Py can translate")
    if data["language"]:
        print(f"    Note: the game starts in {data['language']!r}. The clips are its original language and "
              "only play with that selected.")

    if not english(data["lines"]):
        raise TTSError(f"{name} isn't in English, which is all the voices speak")

    voices, variables, path = load_voices(name, data)
    clips, skipped = plan_clips(data, voices, variables)

    report = os.path.join(cache, "skipped.txt")
    with open(report, "w", encoding="utf-8") as f:
        for line, why in skipped:
            f.write(f"{why}\t{line['id']}\t{line['file']}:{line['line']}\t{line['text']}\n")
    speakers = {l["speaker"] for l in data["lines"]}
    print(f"    {len(data['lines'])} lines, {len(speakers)} speakers, {len(skipped)} lines skipped ({report})")

    if voices["unsure"]:
        print(f"    Voices picked without evidence, please check in {path}: " + ", ".join(voices["unsure"]))

    if args.yaml:
        print(f"    Fill in: {path}")
        return 0

    if args.voices:
        samples, catalog = make_samples(server, data, voices, speakers, cache)
        print(f"    Listen: {samples}\n    Edit:   {path}\n    Voices to choose from: {catalog}")
        return 0

    failed = 0 if args.inject else generate(server, clips, folder)
    count = inject(name, clips, folder)

    result = run_sdk("verify", name)
    if result["missing"] or not result["has_voice"] or result["clips"] != count:
        raise TTSError(f"The game doesn't find {len(result['missing'])} of its {result['clips']} clips")
    print(f"    Injected and checked: {count} lines voiced. To the phone: scripts/push_games.sh {name!r}")
    if failed:
        print(f"    {failed} clips couldn't be made, run it again to retry", file=sys.stderr)
    return failed


def main():
    parser = argparse.ArgumentParser(prog="generate_tts.sh", description="Speaks the dialogue of the games in games/.")
    parser.add_argument("games", nargs="*", help="game folders in games/ (default: all)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--yaml", action="store_true", help="only write the voices file to fill in")
    mode.add_argument("--voices", action="store_true", help="also make a sample per speaker and of every voice")
    mode.add_argument("--inject", action="store_true", help="inject the clips made so far")
    mode.add_argument("--remove", action="store_true", help="take the clips out of the games")
    args = parser.parse_args()

    names = [os.path.basename(g.rstrip("/")) for g in args.games]
    if not names:
        if args.remove:
            parser.error("--remove needs the game folders")
        names = sorted(n for n in os.listdir(GAMES) if not n.startswith(".") and os.path.isdir(os.path.join(GAMES, n)))

    # Being killed stops the server too, like Ctrl-C.
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.default_int_handler)

    os.makedirs(CACHE, exist_ok=True)
    server = Server()
    bad = []
    try:
        for name in names:
            try:
                if args.remove:
                    remove(name)
                elif process(server, name, args):
                    bad.append(name)
            except (TTSError, subprocess.CalledProcessError) as e:
                print(f"    {e}", file=sys.stderr)
                bad.append(name)
            except Exception:
                # A bug here shouldn't stop the other games.
                traceback.print_exc()
                bad.append(name)
    except KeyboardInterrupt:
        sys.exit("\nStopped. Finished clips are kept; run it again to go on.")
    finally:
        server.stop()

    if bad:
        sys.exit("==> Failed: " + ", ".join(bad))


if __name__ == "__main__":
    main()
