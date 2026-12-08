# Added by generate_tts.sh (RenPy Player). Plays the clips in tts_voice/ as the game's voices.
# Remove with: ./generate_tts.sh --remove "<game folder>"

init 1500 python hide:
    import json

    def tts_read_map():
        opener = getattr(renpy, "open_file", None) or renpy.file
        f = opener("tts_voice/map.json")
        try:
            return json.loads(f.read().decode("utf-8"))
        finally:
            f.close()

    clips = tts_read_map()
    game_auto_voice = config.auto_voice

    def tts_auto_voice(tlid):
        # The game's own voices come first.
        fn = None
        if callable(game_auto_voice):
            fn = game_auto_voice(tlid)
        elif game_auto_voice:
            fn = game_auto_voice.format(id=tlid)
        if fn and renpy.loadable(fn):
            return fn

        # The clips speak the game's original language.
        clip = clips.get(tlid)
        if clip and _preferences.language is None:
            return "tts_voice/" + clip
        return fn

    config.has_voice = True
    config.auto_voice = tts_auto_voice
