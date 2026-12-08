"""
Loads a game in the Ren'Py SDK, the way the phone does (same engine, same compat fixes),
and dumps its dialogue, or checks the voice clips injected into it. Run by
scripts/tts_generate.py with the SDK's Python, always on a clone of the game:

    tts_extract.py <sdk> <compat dir> extract|verify <base dir> <save dir> <out.json>
"""

import json
import os
import re
import sys
import types

SDK, COMPAT, MODE, BASEDIR, SAVEDIR, OUT = sys.argv[1:7]

NAME = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*$")


def load_launcher():
    """
    Ren'Py's renpy.py as a module (it isn't importable: the package has the same name).
    """

    fn = os.path.join(SDK, "renpy.py")
    with open(fn, encoding="utf-8") as f:
        source = f.read()

    launcher = types.ModuleType("tts_launcher")
    launcher.__file__ = fn
    sys.modules["tts_launcher"] = launcher
    exec(compile(source, fn, "exec"), launcher.__dict__)
    return launcher


def lookup(renpy, expr):
    """
    The value of a plain name ("mc", "kurama.c"), or None. Nothing is called.
    """

    if not NAME.match(expr):
        return None

    parts = expr.split(".")
    value = vars(renpy.store).get(parts[0])
    for name in parts[1:]:
        value = getattr(value, name, None)
    return value


def speaker_name(renpy, who):
    """
    The displayed name of a say statement's speaker: None for the narrator.
    """

    if not who:
        return None
    if who[0] in "\"'":
        return who[1:-1]

    value = lookup(renpy, who)
    if isinstance(value, str):
        return value
    if value is not None and hasattr(value, "name"):
        name = value.name
        return str(name) if name else None
    return who


def extract(renpy):
    for statement in renpy.ast.default_statements:
        try:
            statement.execute_default(True)
        except Exception:
            pass

    lines = []
    variables = {}

    def collect(text):
        for expr in re.findall(r"(?<!\[)\[([A-Za-z_][\w.]*)(?:![a-z]+)?\]", text):
            value = lookup(renpy, expr)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                variables[expr] = str(value)

    for tid, node in renpy.game.script.translator.default_translates.items():
        block = [node] if isinstance(node, renpy.ast.TranslateSay) else node.block
        voiced = any(str(getattr(n, "line", "")).startswith("voice") for n in block if isinstance(n, renpy.ast.UserStatement))

        for n in block:
            if not isinstance(n, renpy.ast.Say) or not n.what:
                continue
            extends = (n.who or "") in renpy.config.extend_like_characters
            name = None if extends else speaker_name(renpy, n.who)
            collect(n.what)
            collect(name or "")
            lines.append({
                "id": tid, "name": name, "text": n.what, "file": n.filename, "line": n.linenumber,
                "voiced": voiced, "extends": extends,
            })

    # "extend" goes on in the voice of the line before it.
    lines.sort(key=lambda l: (l["file"], l["line"]))
    previous = None
    for l in lines:
        if l.pop("extends"):
            l["name"] = previous
        previous = l["name"]

    return {
        "lines": lines,
        "vars": variables,
        "language": renpy.config.language or renpy.config.default_language,
    }


def verify(renpy):
    """
    Asks the injected voice hook for every clip, as Ren'Py does when a line is shown.
    """

    with renpy.loader.load("tts_voice/map.json") as f:
        clips = json.load(f)

    auto = renpy.config.auto_voice
    missing = []
    for tid in clips:
        fn = auto(tid) if callable(auto) else None
        if not fn or not renpy.loader.loadable(fn, directory="audio"):
            missing.append(tid)

    return {"clips": len(clips), "missing": missing, "has_voice": bool(renpy.config.has_voice)}


def main():
    sys.path.insert(0, COMPAT)
    sys.path.insert(0, SDK)
    launcher = load_launcher()

    import renpy.bootstrap
    import renpy
    import renpy_player_compat

    renpy_player_compat.install()
    import_all = renpy.import_all

    def tts_import_all():
        import_all()

        def command():
            renpy.arguments.ArgumentParser(description="Text to speech.").parse_args()
            result = {"extract": extract, "verify": verify}[MODE](renpy)
            with open(OUT, "w", encoding="utf-8") as f:
                json.dump(result, f, ensure_ascii=False)
            return False

        renpy.arguments.register_command("tts", command)

    renpy.import_all = tts_import_all

    sys.argv = [launcher.__file__, "--savedir", SAVEDIR, BASEDIR, "tts"]
    launcher.main()


main()
