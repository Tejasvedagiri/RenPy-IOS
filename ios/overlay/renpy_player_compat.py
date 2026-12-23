# RenPy Player: runtime fixes that let games made for older Ren'Py versions run
# on the app's engine the way they do on the desktop.
#
# Copied into base/ by scripts/apply_overlay.py and installed by base/main.py.
# Patches are applied right after renpy.import_all(), before its module backup,
# so they survive Ren'Py's reloads.

from __future__ import print_function

import os


def legacy_images_prefix(renpy):
    """
    Ren'Py 7.5.3 / 8.0.3 and older also looked for every file in images/
    (e.g. define gui.text_font = "MyFont.ttf" with the font in game/images/).
    Ren'Py 8.1 kept that for old games; 8.6 dropped it.
    """

    # Neither exists until the game's script has started running.
    version = getattr(renpy.config, "script_version", None) or getattr(renpy.config, "early_script_version", None)

    if not version:
        return False

    version = tuple(version)

    if version <= (6, 99, 5):
        return False

    return version <= (7, 5, 3) or (version[0] == 8 and version <= (8, 0, 3))


def patch_loader(renpy):
    loader = renpy.loader
    get_prefixes = loader.get_prefixes

    def player_get_prefixes(tl=True, directory=None):
        # script_version is only known once the game's script has started, so
        # decide here rather than at startup. Config is reset on reload, so this
        # reapplies itself.
        if "images/" not in renpy.config.search_prefixes and legacy_images_prefix(renpy):
            renpy.config.search_prefixes = list(renpy.config.search_prefixes) + ["images/"]

        return get_prefixes(tl=tl, directory=directory)

    loader.get_prefixes = player_get_prefixes


def source_errors(renpy, data, errors_before):
    """
    True if parsing a .rpy file produced errors: either directly, or in the
    expressions Ren'Py compiles later (which is where it rejects things like
    `if x = True:` that older versions accepted).
    """

    if len(renpy.parser.parse_errors) > errors_before:
        return True

    for expr, context in (data or {}).get("expressions") or ():
        mode = "eval" if context == "unknown" else context

        try:
            renpy.python.py_compile(expr, mode)
        except SyntaxError:
            if context != "unknown":
                return True
        except Exception:
            pass

    return False


def patch_script(renpy):
    Script = renpy.script.Script
    load_file = Script.load_file

    def player_load_file(self, dir, fn):
        """
        Ren'Py 8.6 recompiles every .rpy that comes with an older .rpyc, since
        the .rpyc format marker changed. The game's own engine would have used
        the shipped .rpyc, so a .rpy it never compiled can have errors. When
        that happens, fall back to the shipped .rpyc.
        """

        if not dir or not fn.endswith(".rpy"):
            return load_file(self, dir, fn)

        rpycfn = dir + "/" + fn + "c"

        try:
            with open(rpycfn, "rb") as f:
                shipped_rpyc = f.read()
        except Exception:
            return load_file(self, dir, fn)

        parser = renpy.parser
        errors_before = len(parser.parse_errors)
        deferred_before = {k: list(v) for k, v in parser.deferred_parse_errors.items()}

        data, stmts = load_file(self, dir, fn)

        if not source_errors(renpy, data, errors_before):
            return data, stmts

        # Drop the errors from the failed compile.
        del parser.parse_errors[errors_before:]
        parser.deferred_parse_errors.clear()
        for k, v in deferred_before.items():
            parser.deferred_parse_errors[k].extend(v)

        # load_file() overwrites the .rpyc when the game folder is writable.
        try:
            with open(rpycfn, "rb") as f:
                changed = f.read() != shipped_rpyc

            if changed:
                with open(rpycfn, "wb") as f:
                    f.write(shipped_rpyc)
        except Exception:
            pass

        rpyc_data, rpyc_stmts = load_file(self, dir, fn + "c")

        if rpyc_data is None or rpyc_stmts is None:
            # The shipped .rpyc can't be used either: report the real errors.
            print("RenPy Player: {}c can't be loaded; reporting errors in {}".format(fn, fn))
            return load_file(self, dir, fn)

        print("RenPy Player: {} has errors; using the game's compiled {}c instead".format(fn, fn))
        return rpyc_data, rpyc_stmts

    Script.load_file = player_load_file


# Python 2 module names that Ren'Py 7 games import, and their Python 3 homes.
# cPickle is special-cased in Py2ModuleFinder.
PY2_MODULES = {
    "__builtin__": "builtins",
    "ConfigParser": "configparser",
    "Queue": "queue",
    "copy_reg": "copyreg",
    "thread": "_thread",
    "dummy_thread": "_dummy_thread",
    "repr": "reprlib",
    "urllib2": "urllib.request",
    "urlparse": "urllib.parse",
    "httplib": "http.client",
    "HTMLParser": "html.parser",
    "htmlentitydefs": "html.entities",
    "cookielib": "http.cookiejar",
    "Cookie": "http.cookies",
    "SocketServer": "socketserver",
    "cStringIO": "io",
    "StringIO": "io",
}


_script_version_txt = []


def game_script_version(renpy):
    """
    The Ren'Py version the game was made for, or None if unknown. Reads
    script_version.txt itself when the game's config doesn't have it yet
    (e.g. while Ren'Py compiles the game's Python before init).
    """

    version = getattr(renpy.config, "script_version", None) or getattr(renpy.config, "early_script_version", None)

    if version:
        return tuple(version)

    if not _script_version_txt:
        try:
            import ast

            with renpy.loader.load("script_version.txt") as f:
                _script_version_txt.append(tuple(ast.literal_eval(f.read().decode("utf-8"))))
        except Exception:
            return None

    return _script_version_txt[0]


def python2_game(renpy):
    """
    True unless the game is known to be made for Ren'Py 8 (Python 3).
    """

    version = game_script_version(renpy)

    return not version or version < (8, 0, 0)


class Py2ModuleLoader(object):

    def __init__(self, renpy, name):
        self.renpy = renpy
        self.name = name

    def create_module(self, spec):
        import importlib
        import types

        if self.name == "cPickle":
            # Ren'Py's own pickle wrappers read Python 2 pickles (e.g. old
            # saves the game unpickles itself).
            import pickle

            compat_pickle = self.renpy.compat.pickle

            module = types.ModuleType("cPickle")
            module.__dict__.update((k, v) for k, v in vars(pickle).items() if not k.startswith("__"))
            module.load = compat_pickle.load
            module.loads = compat_pickle.loads
            module.dump = lambda obj, f, protocol=None: compat_pickle.dump(obj, f)
            module.dumps = lambda obj, protocol=None: compat_pickle.dumps(obj)
            return module

        module = importlib.import_module(PY2_MODULES[self.name])
        self.saved = (module.__spec__, getattr(module, "__loader__", None))
        return module

    def exec_module(self, module):
        # The import system sets __spec__ and __loader__ on the module we
        # returned; put the real module's back.
        saved = getattr(self, "saved", None)

        if saved:
            module.__spec__, module.__loader__ = saved


class Py2ModuleFinder(object):
    """
    Lets `import cPickle` and other Python 2 module names work in games made
    for Ren'Py 7, which ran on Python 2.
    """

    def __init__(self, renpy):
        self.renpy = renpy

    def find_spec(self, name, path=None, target=None):
        if name != "cPickle" and name not in PY2_MODULES:
            return None

        if not python2_game(self.renpy):
            return None

        import importlib.machinery

        return importlib.machinery.ModuleSpec(name, Py2ModuleLoader(self.renpy, name))


def patch_imports(renpy):
    import sys

    if not any(isinstance(i, Py2ModuleFinder) for i in sys.meta_path):
        sys.meta_path.append(Py2ModuleFinder(renpy))


def patch_dict_views(renpy):
    """
    On Python 2, dict.keys(), .values() and .items() returned lists, so Ren'Py 7
    games do things like random.choice(d.keys()). Dicts made in game code are
    RevertableDicts; for Python 2 games, make those methods return lists again.
    """

    RevertableDict = renpy.revertable.RevertableDict

    def list_method(view):
        def method(self):
            if python2_game(renpy):
                return list(view(self))

            return view(self)

        method.__name__ = view.__name__
        return method

    RevertableDict.keys = list_method(dict.keys)
    RevertableDict.values = list_method(dict.values)
    RevertableDict.items = list_method(dict.items)


def py2_order_key(x):
    """
    How Python 2 ordered values of different types: None first, then numbers,
    then everything else by type name.
    """

    import numbers

    if x is None:
        return (0, "")

    if isinstance(x, numbers.Number):
        return (1, "")

    return (2, type(x).__name__)


def py2_compare(op, a, b):
    try:
        return op(a, b)
    except TypeError:
        ka = py2_order_key(a)
        kb = py2_order_key(b)

        if ka == kb:
            raise

        return op(ka, kb)


PY2_COMPARE = "_renpy_player_py2_compare"


def patch_comparisons(renpy):
    """
    Python 2 let any two values be ordered (None < 0 is True), and Ren'Py 7
    games rely on it, e.g. `if Q_Giant > 0:` before Q_Giant is set. For Python 2
    games, compile <, <=, > and >= into a call that falls back to Python 2's
    ordering when Python 3 raises TypeError.
    """

    import ast
    import builtins
    import operator

    ops = {
        ast.Lt: "lt",
        ast.LtE: "le",
        ast.Gt: "gt",
        ast.GtE: "ge",
    }

    setattr(builtins, PY2_COMPARE, py2_compare)

    class Py2Comparisons(ast.NodeTransformer):

        def visit_Compare(self, node):
            self.generic_visit(node)

            # Chained comparisons (a < b < c) are left alone.
            if len(node.ops) != 1 or type(node.ops[0]) not in ops:
                return node

            call = ast.Call(
                func=ast.Name(id=PY2_COMPARE, ctx=ast.Load()),
                args=[
                    ast.Attribute(value=ast.Name(id="_renpy_player_operator", ctx=ast.Load()), attr=ops[type(node.ops[0])], ctx=ast.Load()),
                    node.left,
                    node.comparators[0],
                ],
                keywords=[],
            )

            return ast.copy_location(call, node)

    setattr(builtins, "_renpy_player_operator", operator)

    class PlayerWrapNode(object):
        """
        Stands in for renpy.python.wrap_node, which py_compile() runs on every
        piece of game Python.
        """

        def __init__(self, wrap_node):
            self.wrap_node = wrap_node
            self.transformer = Py2Comparisons()

        def visit(self, node):
            node = self.wrap_node.visit(node)

            if python2_game(renpy):
                node = ast.fix_missing_locations(self.transformer.visit(node))

            return node

    if not isinstance(renpy.python.wrap_node, PlayerWrapNode) and type(renpy.python.wrap_node).__name__ != "PlayerWrapNode":
        renpy.python.wrap_node = PlayerWrapNode(renpy.python.wrap_node)

    # Don't reuse bytecode compiled without this.
    CompileCache = renpy.python.CompileCache
    if not CompileCache.MAGIC_NUMBER.endswith(b"_player1"):
        CompileCache.MAGIC_NUMBER = CompileCache.MAGIC_NUMBER + b"_player1"


def patch_missing_expressions(renpy):
    """
    Older Ren'Py compiled a screen property with no value (a bare `xpos` line)
    to an expression of None, and its py_compile() did str(source), so it meant
    `xpos None`. 8.6.2 raises TypeError for it, so compile None as "None".
    """

    py_compile = renpy.python.py_compile
    if getattr(py_compile, "_renpy_player", False):
        return

    def player_py_compile(source, *args, **kwargs):
        if source is None:
            source = "None"
        return py_compile(source, *args, **kwargs)

    player_py_compile._renpy_player = True

    renpy.python.py_compile = player_py_compile
    # pyanalysis imported it by name.
    if renpy.pyanalysis.py_compile is py_compile:
        renpy.pyanalysis.py_compile = player_py_compile


class HoldToSkip(object):
    """
    Holding a finger still on the screen skips like holding CTRL does on the
    desktop, until the finger is lifted. CTRL-skipping stops at text that hasn't
    been seen (unless "skip unseen" is on), so it also keeps clicking, the way
    holding the mouse button down would. Choice menus still need a real tap.
    Presses on buttons and bars, drags, and buttons with their own longpress
    action are left alone.
    """

    def __init__(self, renpy):
        self.renpy = renpy
        self.down_time = None
        self.down_pos = None
        self.skipping = False
        self.last_click = 0

    def event(self, ev):
        renpy = self.renpy
        pygame = renpy.display.core.pygame

        if ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
            self.down_time = renpy.display.core.get_time()
            self.down_pos = ev.pos
            self.stop()

        elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
            self.down_time = None
            self.stop()

        elif ev.type == pygame.MOUSEMOTION and self.down_time is not None:
            x, y = ev.pos
            dx, dy = x - self.down_pos[0], y - self.down_pos[1]
            if (dx * dx + dy * dy) ** 0.5 > renpy.config.longpress_radius:
                self.down_time = None

    def periodic(self):
        renpy = self.renpy
        interface = renpy.display.interface

        if interface is None or not getattr(interface, "touch", False):
            return

        if self.skipping:
            # The release was swallowed by ignore_touch, so it never reached event().
            if not interface.ignore_touch:
                self.stop()
                return

            # "dismiss" advances dialogue and pauses, but doesn't select buttons.
            now = renpy.display.core.get_time()
            if now - self.last_click >= renpy.config.skip_delay / 1000.0:
                self.last_click = now
                renpy.exports.queue_event("dismiss")
            return

        if self.down_time is None:
            return

        if renpy.display.core.get_time() - self.down_time < renpy.config.longpress_duration:
            return

        self.down_time = None

        # A button's own longpress, or a press on a button or bar. The
        # click-to-continue behaviors also take focus, so they don't count.
        if interface.ignore_touch:
            return

        behavior = renpy.display.behavior
        focused = renpy.display.focus.get_focused()
        if focused is not None and not isinstance(focused, (behavior.SayBehavior, behavior.DismissBehavior)):
            return

        # The same checks as holding CTRL (renpy.display.behavior.skipping).
        if not renpy.config.allow_skipping or not renpy.store._skipping:
            return
        if (interface.text_rect is not None) and not renpy.config.skip_during_text:
            return

        renpy.exports.vibrate(renpy.config.longpress_vibrate)
        # Ignore the rest of the touch, so lifting the finger doesn't click.
        interface.after_longpress()

        self.skipping = True
        self.last_click = renpy.display.core.get_time()
        renpy.config.skipping = "slow"
        renpy.exports.restart_interaction()

    def stop(self):
        if not self.skipping:
            return

        self.skipping = False
        if self.renpy.config.skipping == "slow":
            self.renpy.config.skipping = None
            self.renpy.exports.restart_interaction()


def patch_hold_to_skip(renpy):
    """
    Touch screens have no CTRL key, so a long press skips instead.
    """

    skipping = renpy.display.behavior.skipping
    if getattr(skipping, "_renpy_player", False):
        return

    hold = HoldToSkip(renpy)

    def player_skipping(ev):
        hold.event(ev)
        return skipping(ev)

    player_skipping._renpy_player = True

    renpy.display.behavior.skipping = player_skipping
    renpy.config.periodic_callbacks.append(hold.periodic)


class ScreenKeyboard(object):
    """
    While a text input is shown, Ren'Py opens the on-screen keyboard again as
    soon as it closes, so it couldn't be put away (iPhone keyboards have no
    hide key, and the iPad's did nothing). Now a tap outside the input closes
    it, and so does the iPad's hide key. It stays closed until the input is
    tapped again.
    """

    def __init__(self, renpy):
        self.renpy = renpy
        # The keyboard has been seen on screen for this input.
        self.shown = False
        # The player put the keyboard away.
        self.hidden = False

    def key(self):
        key = self.renpy.display.core.pygame.key
        if not key.has_screen_keyboard_support():
            return None
        return key

    def event(self, ev):
        renpy = self.renpy
        pygame = renpy.display.core.pygame
        interface = renpy.display.interface

        if ev.type != pygame.MOUSEBUTTONDOWN or ev.button != 1:
            return
        if interface is None or interface.text_rect is None:
            return

        key = self.key()
        if key is None:
            return

        # The input's text can be narrow (or empty), so the whole width of the
        # screen around its line counts as the input.
        x, y = renpy.display.draw.get_mouse_pos()
        _rx, ry, _rw, rh = interface.text_rect
        pad = max(rh, renpy.config.screen_height * 0.05)

        if ry - pad <= y <= ry + rh + pad:
            if self.hidden:
                self.hidden = False
                key.start_text_input()

        elif not self.hidden and key.is_screen_keyboard_shown():
            self.hidden = True
            self.shown = False
            key.stop_text_input()

    def update_text_rect(self, interface, update_text_rect):
        renpy = self.renpy
        key = self.key()

        if key is None:
            return update_text_rect(interface)

        if interface.keyboard_focused and (interface.text_rect is not None or renpy.store._text_rect is not None):
            if key.is_screen_keyboard_shown():
                self.shown = True
            elif self.shown:
                # Closed with the iPad's hide key (SDL stops text input then).
                self.shown = False
                self.hidden = True

        if not self.hidden:
            rv = update_text_rect(interface)
        else:
            start_text_input = key.start_text_input
            key.start_text_input = lambda: None

            try:
                rv = update_text_rect(interface)
            finally:
                key.start_text_input = start_text_input

        # The input is gone; the next one opens the keyboard again.
        if interface.old_text_rect is None:
            self.shown = False
            self.hidden = False

        return rv


def patch_screen_keyboard(renpy):
    """
    Lets the player put the on-screen keyboard away during text input.
    """

    Interface = renpy.display.core.Interface
    update_text_rect = Interface.update_text_rect

    if getattr(update_text_rect, "_renpy_player", False):
        return

    keyboard = ScreenKeyboard(renpy)
    skipping = renpy.display.behavior.skipping

    def player_update_text_rect(self):
        return keyboard.update_text_rect(self, update_text_rect)

    # Called with every event, after the mouse position is updated.
    def player_skipping(ev):
        keyboard.event(ev)
        return skipping(ev)

    player_update_text_rect._renpy_player = True
    player_skipping._renpy_player = True

    Interface.update_text_rect = player_update_text_rect
    renpy.display.behavior.skipping = player_skipping


def patch_synced_persistent(renpy):
    """
    scripts/sync_saves.py copies the persistent data of the player's other
    devices into <savedir>/sync-inbox/. Merge it in when the game starts, the
    way Ren'Py merges persistent data from several save locations, so seen
    text, unlocks and endings carry over. Each device keeps its own preferences.
    """

    init = renpy.savelocation.init
    if getattr(init, "_renpy_player", False):
        return

    def merge_inbox():
        inbox = os.path.join(renpy.config.savedir, "sync-inbox")
        if not os.path.isdir(inbox):
            return

        merged = False
        for name in sorted(os.listdir(inbox)):
            fn = os.path.join(inbox, name)
            if not name.endswith(".persistent"):
                continue

            # None if it's unreadable or signed by a device that isn't trusted
            # yet; keep it for the next start (the next sync replaces it).
            other = renpy.persistent.load(fn)
            if other is None:
                continue

            other.__dict__.pop("_preferences", None)
            (getattr(other, "_changed", None) or {}).pop("_preferences", None)
            renpy.persistent.merge(other)
            merged = True
            os.unlink(fn)

        if merged:
            renpy.persistent.save()

    def player_init():
        init()
        try:
            merge_inbox()
        except Exception:
            import traceback
            traceback.print_exc()

    player_init._renpy_player = True

    renpy.savelocation.init = player_init


def fullscreen_window_backgrounds(renpy):
    """
    The names of window styles that fill the screen while their background is
    a plain image smaller than the screen. A plain image isn't stretched, so it
    shows as a dark band across the top. Seen when a game makes its say window
    full-screen with `background None`, and the template's leftover
    `style window: variant "small"` puts gui/phone/textbox.png back on phones.
    """

    rv = []

    for name in ("window", "nvl_window"):
        try:
            s = getattr(renpy.store.style, name)
            bg = s.background
        except Exception:
            continue

        if not isinstance(bg, renpy.display.im.ImageBase):
            continue

        # ysize sets yminimum (and ymaximum).
        ymin = s.yminimum
        if not (s.yfill or (isinstance(ymin, (int, float)) and ymin >= renpy.config.screen_height)):
            continue

        try:
            height = renpy.display.im.load_surface(bg).get_height()
        except Exception:
            continue

        if height < renpy.config.screen_height:
            rv.append(name)

    return rv


def patch_fullscreen_window_background(renpy):
    """
    Drops the background of a full-screen window style when it's a plain image
    smaller than the screen (see fullscreen_window_backgrounds).
    """

    style = renpy.style
    if getattr(style.build_styles, "_renpy_player", False):
        return

    def fix():
        try:
            names = fullscreen_window_backgrounds(renpy)
        except Exception:
            import traceback
            traceback.print_exc()
            return False

        for name in names:
            print("RenPy Player: dropped the background of full-screen style", name)
            setattr(getattr(renpy.store.style, name), "background", None)

        return bool(names)

    def wrap(build):
        def player_build(*args, **kwargs):
            rv = build(*args, **kwargs)
            if fix():
                # Styles that inherit the background have to be rebuilt.
                rv = build(*args, **kwargs)
            return rv

        player_build._renpy_player = True
        return player_build

    style.build_styles = wrap(style.build_styles)
    style.rebuild = wrap(style.rebuild)


def is_local_host(host):
    """
    True for loopback addresses and "localhost", the only hosts games may reach.
    """

    import ipaddress

    if isinstance(host, bytes):
        host = host.decode("utf-8", "replace")
    host = str(host).split("%")[0]

    if host.lower() in ("localhost", "localhost.", ""):
        return True

    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def patch_no_network(renpy):
    """
    The app never talks to the internet: name lookups and connections to
    anything but this device fail, and opening a URL does nothing. Covers game
    code, renpy.fetch, urllib and requests, which all go through socket.
    """

    import errno
    import socket

    if getattr(socket.getaddrinfo, "_renpy_player", False):
        return

    def blocked(what):
        print("RenPy Player: blocked network access to", what)
        return OSError(errno.ENETUNREACH, "Network access is disabled in RenPy Player")

    def check_address(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0] if isinstance(address, tuple) else address
            if not is_local_host(host):
                raise blocked(host)

    def wrap_address(name, address_index):
        method = getattr(socket.socket, name)

        def player_method(self, *args):
            check_address(self, args[address_index])
            return method(self, *args)

        setattr(socket.socket, name, player_method)

    wrap_address("connect", 0)
    wrap_address("connect_ex", 0)
    # sendto(data, address) or sendto(data, flags, address).
    sendto = socket.socket.sendto

    def player_sendto(self, *args):
        check_address(self, args[-1])
        return sendto(self, *args)

    socket.socket.sendto = player_sendto

    def wrap_lookup(name):
        lookup = getattr(socket, name)

        def player_lookup(host, *args, **kwargs):
            if not is_local_host(host if host is not None else ""):
                raise socket.gaierror(socket.EAI_NONAME, "Network access is disabled in RenPy Player")
            return lookup(host, *args, **kwargs)

        player_lookup._renpy_player = True
        setattr(socket, name, player_lookup)

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
        wrap_lookup(name)

    def player_open_url(url):
        print("RenPy Player: blocked opening", url)

    # Game code's renpy is renpy.exports, so OpenURL calls this too.
    renpy.exports.open_url = player_open_url


def patch_newer_game_version(renpy):
    """
    Games made with a newer Ren'Py than the app's see that version in
    renpy.version_tuple, so checks like `if renpy.version_tuple < (8, 6, 3, 0):
    raise ...` in python early don't stop them (seen with Ren'Py 8.6.3).
    """

    Script = renpy.script.Script
    load_script = Script.load_script

    def player_load_script(self):
        version = game_script_version(renpy)
        engine = renpy.version_tuple

        if version and len(version) >= 3 and tuple(version[:3]) > tuple(engine[:3]):
            reported = type(engine)(*(tuple(version[:3]) + (engine[3],)))
            print("RenPy Player: reporting Ren'Py version", reported[:3], "for the game")
            renpy.version_tuple = reported
            renpy.exports.version_tuple = reported

        return load_script(self)

    Script.load_script = player_load_script


def patch_language_gui_rebuild(renpy):
    """
    Ren'Py 8.4.1 started re-running every `define gui.*` statement whenever the
    language changes, including the first time at startup. Older games can
    rebind names those defines use after init (e.g. `_p = "movie.webm"` in an
    init 900 block breaks `define gui.about = _p(...)`), and the error leaves
    the game's deferred styles unapplied ("Style 'quick_bar_box' does not
    exist", seen with Ren'Py 8.0.3). For those games only gui.rebuild()
    re-runs the defines, as it did in their engine.
    """

    translation = renpy.translation
    change_language = translation.change_language

    if getattr(change_language, "_renpy_player", False):
        return

    redefine = renpy.ast.redefine
    skip_gui = []

    def player_redefine(stores):
        # gui._apply_rebuild redefines store.gui, then runs the gui.variant
        # functions, which still run.
        if skip_gui and list(stores) == ["store.gui"]:
            return

        return redefine(stores)

    def player_change_language(language, force=False, rebuild=False):
        version = game_script_version(renpy)

        if rebuild or not version or version >= (8, 4, 1):
            return change_language(language, force=force, rebuild=rebuild)

        skip_gui.append(True)

        try:
            return change_language(language, force=force, rebuild=rebuild)
        finally:
            skip_gui.pop()

    player_change_language._renpy_player = True
    renpy.ast.redefine = player_redefine
    translation.change_language = player_change_language
    renpy.exports.change_language = player_change_language


def apply(renpy):
    patch_loader(renpy)
    patch_newer_game_version(renpy)
    patch_script(renpy)
    patch_imports(renpy)
    patch_dict_views(renpy)
    patch_comparisons(renpy)
    patch_missing_expressions(renpy)
    patch_hold_to_skip(renpy)
    patch_screen_keyboard(renpy)
    patch_synced_persistent(renpy)
    patch_fullscreen_window_background(renpy)
    patch_no_network(renpy)
    patch_language_gui_rebuild(renpy)


def install():
    import renpy

    import_all = renpy.import_all

    def player_import_all():
        import_all()
        apply(renpy)

    renpy.import_all = player_import_all
