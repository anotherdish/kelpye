"""The ``init.py`` of tests that type keys: the starter's Plugins and Agent
Permissions, with keys of the tests' own.

Nothing here reads a default key (``Plugin.keys``, ``CORE_KEYS``, the
starter's mounts, a Setting's default key table), so changing one breaks no
test. Bind here what a test types; a test about one binding binds it itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kelpye.interfaces import core_defaults as core
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, PREFIX_HELP_KEY, VISIT_KEYS
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, UserApi
from kelpye.interfaces.text.buffer_type import PROMPT, SPECIAL
from kelpye.interfaces.ui.keymap import ANY_STATE, KeyBind, KeyMount
from kelpye_core_plugins import (
    BuffersPicker,
    EvilPlugin,
    ExportKeys,
    FilesPicker,
    FindAndPickPlugin,
    GrepWordPicker,
    LiveGrepPicker,
    SyntaxPlugin,
    WorkspacesPicker,
    starter,
)
from kelpye_core_plugins.annotations import interfaces as annotations
from kelpye_core_plugins.assistant import interfaces as assistant
from kelpye_core_plugins.bufferline import interfaces as bufferline
from kelpye_core_plugins.completion.interfaces import AT_POINT, MENU, MenuAction
from kelpye_core_plugins.evil.interfaces import EMACS, INSERT, NORMAL, OPERATOR_PENDING, VISUAL
from kelpye_core_plugins.filedial import interfaces as filedial
from kelpye_core_plugins.filedial.implementations.picker import PARENT, DirPicker
from kelpye_core_plugins.findandpick.implementations.pickers.search import SWITCH
from kelpye_core_plugins.findandpick.interfaces import RESULTS
from kelpye_core_plugins.lang import interfaces as lang
from kelpye_core_plugins.notify.interfaces import CLICK, TOASTS
from kelpye_core_plugins.repl import interfaces as repl
from kelpye_core_plugins.terminal import interfaces as terminal

type Target = str | tuple[str, Mapping[str, Any]]


def binds(table: Mapping[str, Target]) -> tuple[KeyBind, ...]:
    """``{keys: command}`` or ``{keys: (command, args)}`` as bindings."""
    return tuple(KeyBind(k, t) if isinstance(t, str) else KeyBind(k, *t) for k, t in table.items())


def move(motion: str, **args: Any) -> Target:
    return "evil-move", {"motion": motion, **args}


def start(operator: str) -> Target:
    return "evil-operator-start", {"operator": operator}


def apply(**args: Any) -> Target:
    return "evil-operator-apply", args


def state(name: Any) -> Target:
    return "evil-state-set", {"state": name.name}


def pointer(command: str) -> dict[str, Target]:
    return {k: (command, {"action": a}) for k, a in (
        ("<mouse-1>", "click"), ("<mouse-1-drag>", "drag"), ("<double-mouse-1>", "word"),
        ("<triple-mouse-1>", "line"), ("<wheel-up>", "wheel-up"), ("<wheel-down>", "wheel-down"))}


INSERTING = KeyDefault("text-insert")
DIGITS: dict[str, Target] = {str(n): ("evil-argument-digit", {"digit": n}) for n in range(10)}
MOTIONS = {
    "h": "left", "l": "right", "j": "down", "k": "up", "w": "word", "b": "back-word", "e": "word-end",
    "$": "line-end", "G": "buffer-end", ")": "sentence", "}": "paragraph", "f": "find", ";": "repeat-find",
    ",": "reverse-find", "H": "view-top", "M": "view-middle", "L": "view-bottom", "n": "search-next",
    "N": "search-prev", "*": "search-word",
}
OBJECTS: dict[str, dict[str, Any]] = {
    "w": {"object": "word"}, "(": {"object": "bracket", "char": "("}, '"': {"object": "quote", "char": '"'}}
CHAR_BACK: Target = ("delete", {"unit": "char", "count": -1})

EVIL = (
    KeyOffer(None, *binds({
        **DIGITS, **{k: move(m) for k, m in MOTIONS.items()}, **pointer("evil--mouse"),
        '"': "evil-register-use", "d": start("delete"), "y": start("yank"), "c": start("change"),
        ">": start("shift-right"), "x": apply(operator="delete", motion="right"),
        "D": apply(operator="delete", motion="line-end"), "~": "evil-char-case-toggle", "r": "evil-char-replace",
        "i": ("evil-insert", {"at": "here"}), "a": ("evil-insert", {"at": "after"}),
        "A": ("evil-insert", {"at": "line-end"}),
        "o": ("evil-line-open", {"above": False}), "O": ("evil-line-open", {"above": True}),
        "v": ("evil-visual", {"kind": "char"}), "V": ("evil-visual", {"kind": "line"}),
        "p": ("evil-paste", {"after": True}), "P": ("evil-paste", {"after": False}),
        "J": ("evil-lines-join", {"spaces": True}), "u": "undo", "C-r": "redo", ".": "evil-repeat",
        "q": "evil-macro-toggle", "@": "evil-macro-execute", "m": "evil-mark-set",
        "/": ("evil-search", {"backward": False}), ":": "evil-ex", "C-o": ("evil-jump", {"steps": -1}),
        "ESC": "evil--normal-escape", "C-z": state(EMACS),
    }), state=NORMAL),
    KeyOffer(None, *binds({
        **DIGITS, **{k: move(m, extend=True) for k, m in MOTIONS.items()}, **pointer("evil--mouse"),
        **{f"i {k}": ("evil-visual-object-select", {**o, "inner": True}) for k, o in OBJECTS.items()},
        "d": apply(operator="delete", motion="selection"), "y": apply(operator="yank", motion="selection"),
        "c": apply(operator="change", motion="selection"), "ESC": state(NORMAL),
    }), state=VISUAL),
    KeyOffer(None, *binds({
        **DIGITS, **{k: apply(motion=m) for k, m in MOTIONS.items()},
        **{f"i {k}": apply(**o, inner=True) for k, o in OBJECTS.items()},
        **{f"a {k}": apply(**o, inner=False) for k, o in OBJECTS.items()},
        **dict.fromkeys(("d", "y", "c", ">", "u"), apply(motion="line")), "ESC": state(NORMAL),
    }), state=OPERATOR_PENDING),
    KeyOffer(None, *binds({
        **pointer("evil--mouse"),
        "ESC": "evil-normal", "RET": "newline-insert", "TAB": "indent-insert", "DEL": CHAR_BACK,
        "C-o": "evil-normal-once",
        "<left>": ("move", {"unit": "column", "count": -1}), "<right>": ("move", {"unit": "column", "count": 1}),
    }), INSERTING, state=INSERT),
    KeyOffer(None, *binds({
        "C-a": ("move", {"unit": "line-start"}), "C-d": ("delete", {"unit": "char"}), "C-z": state(NORMAL),
    }), INSERTING, state=EMACS),
    KeyOffer(None, *binds({
        "RET": "prompt-accept", "TAB": "prompt-next", "ESC": "evil-normal", "DEL": CHAR_BACK,
    }), INSERTING, at=PROMPT, state=INSERT),
    KeyOffer(None, *binds({
        "RET": "prompt-accept", "ESC": "prompt-cancel", "q": "prompt-cancel", "j": "prompt-next",
        "k": "prompt-previous", "g g": ("prompt-select", {"index": 0}), "G": ("prompt-select", {"index": -1}),
        **dict.fromkeys(("SPC", ":", "/", "@", "o", "O", "v", "V", "C-w", "C-z", "Z", "m", ".", "]"), "ignore"),
    }), at=PROMPT, state=NORMAL),
    KeyOffer(core.GOTO, *binds({
        "g": move("buffer-start"), "j": move("line-down"), "k": move("line-up"), "0": move("row-start"),
        "$": move("row-end"), "u": start("lower"), "U": start("upper"), "i": ("evil-insert", {"at": "last-insert"}),
    })),
)

TERMINAL_MOUSE_KEYS: dict[str, Target] = {
    **dict.fromkeys(pointer(""), terminal.TERMINAL_MOUSE), "<mouse-1-release>": terminal.TERMINAL_MOUSE,
    "C-<mouse-1>": terminal.TERMINAL_OPEN_LINK, "s-<mouse-1>": terminal.TERMINAL_OPEN_LINK,
}
TERMINALS = (
    KeyOffer(core.OPEN, KeyBind("t", terminal.TERMINAL_NEW)),
    KeyOffer(None, *binds({**TERMINAL_MOUSE_KEYS, "M-x": core.EXECUTE_COMMAND, "C-v": terminal.TERMINAL_PASTE}),
             KeyDefault(terminal.TERMINAL_INPUT, keys="all"), at=terminal.TERMINAL_TYPE, state=terminal.TERMINAL),
    KeyOffer(None, *binds({
        **TERMINAL_MOUSE_KEYS,
        **dict.fromkeys(("i", "a", "I", "A", "o", "O", "q", "<insert>"), terminal.TERMINAL_MODE),
        **dict.fromkeys(("v", "V", "d", "c", "x", "X", "D", "C", "s", "S", "R", "~", "J", "u", "C-r", "."),
                        terminal.TERMINAL_READ_ONLY),
        **dict.fromkeys(("p", "P", "C-v"), terminal.TERMINAL_PASTE),
        "r": terminal.TERMINAL_RESTART, "C-c": terminal.TERMINAL_COPY, "RET": terminal.TERMINAL_OPEN_LINK,
    }), at=terminal.TERMINAL_TYPE, state=NORMAL),
    KeyOffer(terminal.TERMINAL_ESCAPE, KeyBind("C-n", terminal.TERMINAL_COPY_MODE),
             KeyBind("C-q", terminal.TERMINAL_QUOTE), KeyBind("g", terminal.TERMINAL_SEND_KEY, {"keys": "C-g"}),
             *(KeyBind(k, terminal.TERMINAL_SEND_KEY, {"keys": k}) for k in ("C-\\", "C-v", "M-x", "M-SPC"))),
)

ASSISTANTS = (
    KeyOffer(core.AGENTS, KeyBind("r", assistant.REWIND), KeyBind("c", assistant.CONTEXT)),
    KeyOffer(core.CTL_C, KeyBind("C-c", assistant.SUBMIT), KeyBind("C-k", assistant.CANCEL), at=assistant.ASSISTANT),
    KeyOffer(None, *binds({
        "RET": assistant.SUBMIT, "M-RET": assistant.SUBMIT_NOW, "S-RET": "newline-insert", "C-j": "newline-insert",
        "<up>": (assistant.RECALL, {"delta": -1}), "<down>": (assistant.RECALL, {"delta": 1}),
        "ESC": assistant.BROWSE, "DEL": CHAR_BACK, "C-/": "undo", "C-u": ("delete", {"unit": "line-start"}),
        "C-e": ("move", {"unit": "line-end"}), "<left>": ("move", {"unit": "char", "count": -1}),
    }), INSERTING, at=assistant.ASSISTANT, state=assistant.TYPING),
    KeyOffer(None, *binds({
        "RET": assistant.OPEN_ENTRY, "TAB": assistant.TOGGLE_ENTRY, "i": (assistant.TYPE, {"at": "here"}),
        "a": (assistant.TYPE, {"at": "after"}), "A": (assistant.TYPE, {"at": "end"}),
    }), at=assistant.ASSISTANT, state=NORMAL),
    KeyOffer(None, *binds({
        "RET": assistant.TURN_GOTO, "TAB": assistant.TURN_TOGGLE, "d": assistant.TURN_DIFF,
    }), at=assistant.BRANCHES),
)

ANNOTATING = (
    KeyOffer(annotations.ANNOTATIONS, KeyBind("m", annotations.SHOW)),
    KeyOffer(annotations.WALKTHROUGH_KEYS, KeyBind("s", annotations.WALKTHROUGH_SAVE),
             KeyBind("q", annotations.WALKTHROUGH_STOP)),
    KeyOffer(core.NEXT, KeyBind("a", annotations.NEXT)),
    KeyOffer(core.NEXT, KeyBind("w", annotations.WALKTHROUGH_NEXT), at=annotations.WALKTHROUGH),
    KeyOffer(core.PREVIOUS, KeyBind("w", annotations.WALKTHROUGH_PREVIOUS), at=annotations.WALKTHROUGH),
    KeyOffer(None, *binds({
        "RET": annotations.WALKTHROUGH_GOTO, "<mouse-1>": annotations.WALKTHROUGH_GOTO,
        "n": annotations.WALKTHROUGH_NEXT, "p": annotations.WALKTHROUGH_PREVIOUS, "q": annotations.WALKTHROUGH_STOP,
    }), at=annotations.OUTLINE),
    KeyOffer(None, KeyBind("q", annotations.POPUP_CLOSE), KeyBind("RET", annotations.ASK), at=annotations.POPUP),
)

REPL = (
    KeyOffer(None, *binds({
        "RET": repl.CONSOLE_SUBMIT, "TAB": repl.CONSOLE_COMPLETE, "DEL": CHAR_BACK,
        **dict.fromkeys(("<up>", "C-p", "M-p"), (repl.CONSOLE_HISTORY, {"delta": -1})),
        **dict.fromkeys(("<down>", "C-n", "M-n"), (repl.CONSOLE_HISTORY, {"delta": 1})),
    }), INSERTING, at=repl.REPL, state=repl.IPYTHON),
    KeyOffer(core.CTL_C, KeyBind("C-k", repl.CONSOLE_CANCEL), at=repl.REPL),
)

FILEDIAL = (
    KeyOffer(core.FILE, KeyBind("m", filedial.FILE_MOVE)),
    KeyOffer(core.PLAIN, KeyBind("M--", filedial.DIR_PICK)),
    KeyOffer(core.TYPING, KeyBind("M--", filedial.DIR_PICK)),
    KeyOffer(None, KeyBind("RET", filedial.MOVE_FINISH), KeyBind("M-x", "ignore"), KeyBind("TAB", "ignore"),
             at=filedial.MOVE_PATH),
    KeyOffer(None, *(KeyBind(k, filedial.MOVE_FINISH, {"accept": False}) for k in ("ESC", "q")),
             at=filedial.MOVE_PATH, state=NORMAL),
)

KEYS: tuple[KeyOffer, ...] = (
    *EVIL, *TERMINALS, *ASSISTANTS, *ANNOTATING, *REPL, *FILEDIAL,
    KeyOffer(None, KeyBind("M-x", core.EXECUTE_COMMAND)),
    KeyOffer(None, KeyBind("q", "view-close"), at=SPECIAL),
    KeyOffer(None, KeyBind("<mouse-1>", CLICK), at=TOASTS),
    KeyOffer(None, KeyBind("<mouse-1>", bufferline.CLICK), KeyBind("<mouse-2>", bufferline.CLOSE_CLICK),
             at=bufferline.BUFFERLINE),
    KeyOffer(core.LEADER, KeyBind("/", "findandpick-live-grep"), KeyBind("*", "findandpick-grep-word"),
             KeyBind("'", "findandpick-resume")),
    KeyOffer(core.FILE, KeyBind("f", "findandpick-files"), KeyBind("w", "buffer-write")),
    KeyOffer(core.BUFFER, KeyBind("b", "findandpick-buffers")),
    KeyOffer(core.HELP, KeyBind("a", "findandpick-commands"), KeyBind("b", "findandpick-keymaps")),
    KeyOffer(core.NEXT, KeyBind("q", "findandpick-result-next"), at=RESULTS),
    KeyOffer(core.TYPING, KeyBind("C-n", AT_POINT)),
    KeyOffer(core.GOTO, KeyBind("d", lang.DEFINITION)),
)


def bind(api: UserApi, *offers: KeyOffer) -> None:
    """Bind ``offers`` as config code would, without ``bind_keys``, which binds the core's defaults too."""
    for offer in offers:
        at = api.at(offer.at) if offer.at is not None else api
        if offer.keyspace is not None:
            keymap = at.keyspace(offer.keyspace)
        else:
            keymap = at.keymap if offer.state is None else at.state_keymap(offer.state)
        for entry in offer.entries:
            if isinstance(entry, KeyDefault):
                keymap.set_default(entry.command, keys=entry.keys)
            else:
                keymap.bind(entry)


def bind_settings(api: UserApi) -> None:
    """The Settings that hold keys."""
    api.values.set(PREFIX_HELP_KEY, "C-h")
    api.values.set(VISIT_KEYS, {"C-c C-c": "visit-done", "C-c C-k": "visit-cancel"})
    api.enable(EvilPlugin, escape_keys="jk")
    api.enable(FindAndPickPlugin, keys={ANY_STATE: {
        "TAB": "mark", "C-q": "export", "C-v": "vsplit", "C-s": "split", "C-SPC": "refine", "C-n": "next",
        "C-p": "previous", "C-j": "next", "C-k": "previous", "C-u": "preview-up", "C-d": "preview-down"}})
    api.configure(BuffersPicker, keys={NORMAL: {"d d": "kill"}})
    for picker in (FilesPicker, LiveGrepPicker, GrepWordPicker):
        api.configure(picker, keys={ANY_STATE: {"M-w": SWITCH}})
    api.configure(WorkspacesPicker, keys={NORMAL: {"s": "select"}, INSERT: {"M-s": "select"}})
    api.configure(DirPicker, keys={ANY_STATE: {"M--": PARENT}})
    api.configure(ExportKeys, keys={ANY_STATE: {"RET": "goto"}})
    menu = api.settings.find(f"{MENU}.keys")
    assert menu is not None
    api.values.set(menu, {"C-n": MenuAction.NEXT, "<down>": MenuAction.NEXT, "C-p": MenuAction.PREVIOUS,
                          "<up>": MenuAction.PREVIOUS, "TAB": MenuAction.ACCEPT, "C-y": MenuAction.ACCEPT,
                          "C-e": MenuAction.DISMISS})


def activate(api: UserApi) -> None:
    for plugin in starter.PLUGINS:
        api.enable(plugin)
    api.enable(SyntaxPlugin, install="auto")
    bind(api, *KEYS)
    bind_settings(api)
    leader = KeyMount("SPC", core.LEADER)
    for key_state in (NORMAL, VISUAL):
        api.state_keymap(key_state).bind(
            leader, KeyMount("]", core.NEXT), KeyMount("[", core.PREVIOUS), KeyMount("g", core.GOTO),
            KeyMount((), core.PLAIN))
    api.state_keymap(INSERT).bind(KeyMount((), core.TYPING))
    api.keymap.bind(KeyMount("C-h", core.HELP), KeyMount("C-c", core.CTL_C))
    api.at(PROMPT).keymap.hide("M--")  # a prompt takes typing
    api.at(terminal.TERMINAL_TYPE).state_keymap(terminal.TERMINAL).bind(KeyMount("C-\\", terminal.TERMINAL_ESCAPE))
    api.keyspace(core.LEADER).bind(
        KeyMount("f", core.FILE), KeyMount("b", core.BUFFER), KeyMount("h", core.HELP), KeyMount("o", core.OPEN),
        KeyMount("a", core.AGENTS))
    api.keyspace(core.AGENTS).bind(
        KeyMount("m", annotations.ANNOTATIONS), KeyMount("w", annotations.WALKTHROUGH_KEYS))
    api.values.update(AGENT_PERMISSIONS, core.CORE_AGENT_PERMISSIONS)
    for plugin in starter.PLUGINS:
        api.values.update(AGENT_PERMISSIONS, plugin.agent_permissions)
