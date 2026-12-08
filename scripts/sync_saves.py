#!/usr/bin/env python3
"""
Shares RenPy Player saves between the player's iPhones and iPads.

  scripts/sync_saves.py                # every paired, reachable iPhone and iPad
  scripts/sync_saves.py UDID UDID...   # these devices (./install.sh passes the ones it installed on)

./install.sh runs it after installing. The app should be closed (install.sh relaunches it).

For each game (Documents/saves/<game>/ on each device):

  * every save slot ends up on every device, newest copy wins (by mtime),
  * each other device's `persistent` goes into sync-inbox/, and the app merges it
    the next time the game starts (patch_synced_persistent in renpy_player_compat.py),
    so seen text, unlocks and endings carry over. Preferences stay per device.
  * Ren'Py's own temporary saves (_reload-*, _tracesave-*), logs and tracebacks are
    left alone.

Ren'Py signs saves and persistent data with a key per device (Documents/security_keys.txt)
and asks before loading anything signed elsewhere, so each device is also told to trust
the others' keys.

Files are only added or replaced, never deleted: a save deleted on one device comes back
from the other. Everything pulled is kept in .cache/saves-backup/ (the last 10 syncs).
Devices that can't be reached are skipped.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKUPS = os.path.join(ROOT, ".cache", "saves-backup")
KEEP_BACKUPS = 10



def built_bundle_id():
    """The bundle id of the last build, like scripts/push_games.sh."""
    import glob
    import plistlib

    configuration = os.environ.get("CONFIGURATION", "Release")
    apps = sorted(glob.glob(os.path.join(ROOT, ".cache", "DerivedData", "Build", "Products",
                                         configuration + "-iphoneos", "*.app")))
    if not apps:
        sys.exit("Set BUNDLE_ID, or run ./install.sh first.")
    with open(os.path.join(apps[0], "Info.plist"), "rb") as f:
        return plistlib.load(f)["CFBundleIdentifier"]


BUNDLE_ID = os.environ.get("BUNDLE_ID") or built_bundle_id()
KEYS = "security_keys.txt"
INBOX = "sync-inbox"


def devicectl_copy(direction, udid, source, destination):
    cmd = [
        "xcrun", "devicectl", "device", "copy", direction, "--quiet",
        "--device", udid,
        "--domain-type", "appDataContainer", "--domain-identifier", BUNDLE_ID,
        "--source", source, "--destination", destination,
    ]
    return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def reachable(udid):
    """
    Whether the app's Documents can be listed (a device with no saves yet is fine).
    """

    cmd = [
        "xcrun", "devicectl", "device", "info", "files", "--quiet",
        "--device", udid,
        "--domain-type", "appDataContainer", "--domain-identifier", BUNDLE_ID,
        "--subdirectory", "Documents",
    ]
    return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def synced(name):
    """
    Whether a file in a game's save folder is shared between devices.
    """

    return name.endswith(".save") and not name.startswith("_")


def read_keys(fn):
    """
    Returns (lines, verifying keys) from a security_keys.txt. A signing-key line
    holds the private key and then the public (verifying) key.
    """

    lines, keys = [], []
    if not os.path.exists(fn):
        return lines, keys

    with open(fn) as f:
        for line in f:
            lines.append(line if line.endswith("\n") else line + "\n")
            parts = line.split()
            if len(parts) == 3 and parts[0] == "signing-key":
                keys.append(parts[2])
            elif len(parts) == 2 and parts[0] == "verifying-key":
                keys.append(parts[1])

    return lines, keys


def main():
    udids = sys.argv[1:]
    if not udids:
        udids = subprocess.run(
            [os.path.join(ROOT, "scripts", "device_udid.sh"), "--all"],
            stdout=subprocess.PIPE, universal_newlines=True, check=True,
        ).stdout.split()
    udids = list(dict.fromkeys(udids))
    if len(udids) < 2:
        print("==> Saves: only one device, nothing to sync")
        return 0

    os.makedirs(BACKUPS, exist_ok=True)
    backup = tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=BACKUPS)

    # 1. Pull.
    pulled = []
    for udid in udids:
        print("==> Saves: reading from", udid)
        dest = os.path.join(backup, udid)
        os.makedirs(dest)
        if not devicectl_copy("from", udid, "Documents/saves", os.path.join(dest, "saves")):
            if not reachable(udid):
                print("    Couldn't read saves from", udid, "(not reachable?); skipping it")
                continue
            # No game has been played on it yet.
            os.makedirs(os.path.join(dest, "saves"))
        devicectl_copy("from", udid, "Documents/" + KEYS, os.path.join(dest, KEYS))
        pulled.append(udid)

    if len(pulled) < 2:
        print("==> Saves: fewer than two devices could be read; nothing synced")
        return 0

    def saves_dir(udid, game=""):
        return os.path.join(backup, udid, "saves", game)

    games = set()
    for udid in pulled:
        games.update(g for g in os.listdir(saves_dir(udid)) if os.path.isdir(saves_dir(udid, g)))

    # 2. Work out what each device is missing.
    out = tempfile.mkdtemp(prefix="renpy-saves-")
    sends = {udid: 0 for udid in pulled}

    for game in sorted(games):
        # Newest copy of each save slot.
        newest = {}
        for udid in pulled:
            d = saves_dir(udid, game)
            if not os.path.isdir(d):
                continue
            for name in os.listdir(d):
                fn = os.path.join(d, name)
                if synced(name) and os.path.isfile(fn):
                    mtime = os.path.getmtime(fn)
                    if name not in newest or mtime > newest[name][0]:
                        newest[name] = (mtime, fn)

        for udid in pulled:
            d = saves_dir(udid, game)
            target = os.path.join(out, udid, "saves", game)

            for name, (mtime, src) in newest.items():
                mine = os.path.join(d, name)
                if os.path.exists(mine) and os.path.getmtime(mine) >= mtime:
                    continue
                os.makedirs(target, exist_ok=True)
                shutil.copy2(src, os.path.join(target, name))
                sends[udid] += 1

            # The other devices' persistent data, to be merged by the app.
            mine = os.path.join(d, "persistent")
            mine_data = open(mine, "rb").read() if os.path.exists(mine) else None
            for other in pulled:
                theirs = os.path.join(saves_dir(other, game), "persistent")
                if other == udid or not os.path.exists(theirs):
                    continue
                if open(theirs, "rb").read() == mine_data:
                    continue
                os.makedirs(os.path.join(target, INBOX), exist_ok=True)
                shutil.copy2(theirs, os.path.join(target, INBOX, other + ".persistent"))
                sends[udid] += 1

    # Trust the other devices' save keys.
    all_keys = {udid: read_keys(os.path.join(backup, udid, KEYS)) for udid in pulled}
    key_files = {}
    for udid in pulled:
        # A device that hasn't run a game yet has no file; Ren'Py adds its own
        # signing key to the file on first launch.
        lines, keys = all_keys[udid]
        extra = []
        for other in pulled:
            for k in all_keys[other][1]:
                if k not in keys and k not in extra:
                    extra.append(k)
        if extra:
            fn = os.path.join(out, udid, KEYS)
            os.makedirs(os.path.dirname(fn), exist_ok=True)
            with open(fn, "w") as f:
                f.writelines(lines)
                f.writelines("verifying-key " + k + "\n" for k in extra)
            key_files[udid] = fn

    # 3. Push. Keys first, so the saves are trusted when the app sees them.
    failed = False
    for udid in pulled:
        if udid in key_files and not devicectl_copy("to", udid, key_files[udid], "Documents/" + KEYS):
            print("    Couldn't update the save keys on", udid)
            failed = True
            continue

        src = os.path.join(out, udid, "saves")
        if not os.path.isdir(src):
            print("==> Saves:", udid, "is up to date")
            continue

        print("==> Saves: sending {} file(s) to {}".format(sends[udid], udid))
        if not devicectl_copy("to", udid, src, "Documents/saves"):
            print("    Couldn't send saves to", udid, "(locked?). Run scripts/sync_saves.py again.")
            failed = True

    shutil.rmtree(out, ignore_errors=True)

    old = sorted(os.listdir(BACKUPS))[:-KEEP_BACKUPS]
    for name in old:
        shutil.rmtree(os.path.join(BACKUPS, name), ignore_errors=True)

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
