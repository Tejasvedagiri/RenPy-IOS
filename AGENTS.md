# Agent notes for RenPy Player

## Rules

- **Never fix the game.** Don't edit anything in `games/` to make a game run. Games come
  from many Ren'Py SDK versions and get re-synced from the NAS, so edits don't stick.
  Fix the app instead, usually in
  [`ios/overlay/renpy_player_compat.py`](ios/overlay/renpy_player_compat.py), gated on the
  game's Ren'Py version (`config.script_version`) where needed.
- Fixes must work for every game made with that Ren'Py version, not only the one that failed.
- The one exception: `./generate_tts.sh` adds `game/zz_tts_voice.rpy` and `game/tts_voice/` to a
  game (the user's choice, so the iOS app isn't involved). It changes no file of the game's own.

## How the app runs games

- Engine: Ren'Py 8.6.2 (Python 3), source in `.cache/renpy-8.6.2-sdk/renpy/`.
  The game's own `renpy/` and `lib/` folders are ignored.
- `scripts/apply_overlay.py` copies `renpy_player_compat.py` into `ios/RenPyPlayer/base/`
  and hooks `install()` into `base/main.py`. Patches are applied right after
  `renpy.import_all()`.
- After changing anything in `ios/overlay/`, run `scripts/setup.sh` (re-applies the
  overlay), then `./install.sh` to build and install on the phone.
- Games are not built into the app. `./install.sh` installs the app, then runs
  `scripts/push_games.sh`, which copies `games/` (minus `renpy/`, `lib/`, executables) into
  the app's `Documents/games` with `devicectl device copy to`. It skips unchanged files by
  mtime, so the staging copy in `.cache/games-stage` uses hard links to keep mtimes.
  `./install.sh --no-games` skips the copy, `--games-only` skips the build.
- The app has the increased memory limit entitlement (`ios/overlay/RenPyPlayer.entitlements`,
  set by `apply_overlay.py`). Without it iOS allows about 3.4 GB on an iPhone 18 Pro and kills
  the app with signal 9 and no crash report or traceback when a scene goes over, e.g. a scene
  built from many 3840×2160 layers. With it the limit is about 5.9 GB. To check how close a game
  gets, log `os_proc_available_memory()` (via ctypes) on the device.
- `setup.sh` rewrites signing settings, so always pass them:
  `TEAM_ID=4YB4ZBB6A3 BUNDLE_ID=com.tejasvedagiri.renpyplayer scripts/setup.sh`.
  Without them the build fails with "requires a development team".

## Debugging a game that fails

1. Read the traceback (screenshot, or `Documents/saves/<game>/traceback.txt` / `log.txt`,
   pulled with `xcrun devicectl device copy from ...`).
2. Find the game's Ren'Py version: `game/script_version.txt`, or `renpy/__init__.py` in
   the game folder.
3. Game scripts are often only in `.rpa` archives / `.rpyc` files. Extract them into the
   scratchpad to read them; never into `games/`.
4. Work out which engine difference (old Ren'Py vs 8.6.2, Python 2 vs 3) causes it and add
   a compat fix. Test it with the SDK's Python before installing.

## Compat fixes so far (`renpy_player_compat.py`)

- `.rpy` that doesn't compile on 8.6.2 → fall back to the game's shipped `.rpyc`.
- Games ≤ 7.5.3 / 8.0.3 → also search `game/images/` for files by name.
- Ren'Py 7 (Python 2) games → Python 2 module names (`cPickle`, `StringIO`, `urllib2`,
  `__builtin__`, ...) import their Python 3 equivalents. `cPickle` uses Ren'Py's
  `renpy.compat.pickle`, which reads Python 2 pickles.
- Ren'Py 7 (Python 2) games → `keys()`, `values()` and `items()` on dicts made in game code
  (RevertableDict) return lists again, so `random.choice(d.keys())` and `d.items()[0]` work.
  (`iteritems`, `has_key`, `unicode` and `xrange` are already provided by Ren'Py 8.)
- Ren'Py 7 (Python 2) games → `<`, `<=`, `>`, `>=` fall back to Python 2 ordering
  (None < numbers < other types) instead of raising TypeError, e.g. `Q_Giant > 0` while
  `Q_Giant` is None. Done by rewriting the AST in `renpy.python.wrap_node`; the bytecode
  cache magic is bumped so old cached bytecode isn't reused.
- Screen properties with no value (a bare `xpos` line) → compiled as `None`, like old
  Ren'Py's `str(source)` did. 8.6.2 raised "TypeError: source must be a string,
  renpy.ast.PyExpr, or ast.Module" (seen with Ren'Py 7.4.10). Done by
  wrapping `renpy.python.py_compile` (and the copy `renpy.pyanalysis` imported).
- All games → holding a finger still for `config.longpress_duration` skips like holding
  CTRL until the finger is lifted, and also queues a "dismiss" every periodic tick so
  unseen text keeps advancing (CTRL-skip alone stalls there). "dismiss" doesn't select
  choice buttons. The release doesn't click. Presses on buttons/bars, drags, and buttons
  with their own longpress action aren't affected; `SayBehavior`/`DismissBehavior` hold
  focus during dialogue, so those don't count as buttons. Done by wrapping
  `renpy.display.behavior.skipping` plus a periodic callback.
- All games → the on-screen keyboard can be put away during text input (`renpy.input`): a tap
  outside the input's line closes it, and so does the iPad's hide key; a tap on the line opens it
  again. 8.6.2 reopened it every frame while an input was shown, and iPhone keyboards have no hide
  key. A hardware keyboard isn't affected. Done in `patch_screen_keyboard` by wrapping
  `Interface.update_text_rect` and `renpy.display.behavior.skipping`.
- All games → a `window`/`nvl_window` style that fills the screen with a plain image
  smaller than the screen as its background loses that background. Plain images aren't
  stretched, so it showed as a dark band across the top on iPhones: the game made its say
  window full-screen with `background None`, and the template's leftover
  `style window: variant "small"` put `gui/phone/textbox.png` back (seen with Ren'Py 8.3.7;
  any phone shows it). Done by wrapping `renpy.style.build_styles` and `rebuild`.
- Games made with a newer Ren'Py than 8.6.2 → `renpy.version_tuple` reports the game's
  version (from `script_version`), so `if renpy.version_tuple < (8, 6, 3, 0): raise ...` in
  `python early` doesn't stop them (seen with 8.6.3, which isn't released yet). Their shipped
  `.rpyc` files don't load on 8.6.2 ("PyExpr was given an invalid value"), so the `.rpy`
  files are compiled on the first launch. Done by wrapping `Script.load_script`.
- All games → no network access: name lookups, `connect`/`connect_ex`/`sendto` to
  anything but loopback raise OSError, and `renpy.open_url` (so `OpenURL`) does nothing.
  Covers game code, `renpy.fetch`, urllib and requests. Done in `patch_no_network` by
  wrapping `socket`; native code (StoreKit, only if a game calls `iap`) isn't covered.
- Games made before Ren'Py 8.4.1 → changing the language (including the first time, at startup)
  doesn't re-run the game's `define gui.*` statements; only `gui.rebuild()` does, as in their
  engine. 8.4.1 started re-running them, which broke games that rebind a name those defines use
  after init (`_p = "movie.webm"` in `init 900` vs `define gui.about = _p(...)`); the error left
  the game's styles unapplied ("Style 'quick_bar_box' does not exist", seen with Ren'Py 8.0.3).
  Done by wrapping `renpy.translation.change_language` and skipping `renpy.ast.redefine` of
  `store.gui` inside it; `gui.variant` functions still run.
- `./install.sh` builds and installs on every paired, reachable iPhone and iPad
  (`scripts/device_udid.sh --all`); `DEVICE=<name or UDID>` limits it to one.
- Saves sync between devices: after installing, `./install.sh` runs `scripts/sync_saves.py`
  (`--no-saves` skips it; it can also be run alone). Save slots: newest mtime wins, never
  deleted (`_reload`/`_tracesave` and logs stay per device). `persistent` can't just be
  overwritten, so the other devices' copies go to `saves/<game>/sync-inbox/` and
  `patch_synced_persistent` merges them with `renpy.persistent.merge()` when the game
  starts (preferences stay per device). Ren'Py signs saves per device
  (`Documents/security_keys.txt` on iOS); the sync adds the other devices' verifying keys
  so their saves load without the "unknown token" prompt and their persistent isn't
  rejected. Pulled copies are kept in `.cache/saves-backup/` (last 10).

## Spoken dialogue (`generate_tts.sh`)

`tts/` is git-ignored, so a fresh clone doesn't have it. Our code is all outside it, in `scripts/`.
To get everything that's needed (Apple Silicon Mac):

1. `brew install uv ffmpeg`
2. `scripts/setup.sh` (with the signing variables above) for the Ren'Py 8.6.2 SDK in `.cache/`.
3. `scripts/setup_tts.sh --models`: Python 3.12 packages into `tts/.venv` (from the lock file in
   `scripts/tts_server/`, including the spaCy English model and espeak-ng), and Kokoro
   (`mlx-community/Kokoro-82M-bf16`, 340 MB).
4. Only for recordings (`Marcus: a.wav`): `scripts/setup_tts.sh --clone` also downloads
   `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16` (4.2 GB) and
   `mlx-community/whisper-large-v3-turbo-asr-fp16` (1.5 GB).
5. `tts/voices.yaml` and `tts/voices/` (recordings) are the user's and exist nowhere else: restore them
   from a backup, or run `./generate_tts.sh --yaml` for a new file with guessed voices. Never delete or
   overwrite them.

`generate_tts.sh` runs `setup_tts.sh` itself (a second when nothing changed), and missing models
download on first use, so steps 3 and 4 only do it ahead of time. Models are in the Hugging Face cache.

How it works, its files and limits are in [`TTS.md`](TTS.md). When changing it:

- Line ids are the engine's translate identifiers, so dialogue is read by the SDK with the compat
  fixes. Ren'Py's `dialogue` command can't be used: it finds nothing in archive-only games.
- The server runs on port 8191, only while clips are made. MLX wants a single thread.
- Breeze TTS 2 (a copy of `Silly/tts` in `tts/`) was tried and sounded much worse than Kokoro. No LLM.
- To test playback on the Mac use a real window: with `SDL_VIDEODRIVER=dummy` voices don't play.
- espeak-ng fails silently when its data path is longer than 160 characters, so not in deep folders.
