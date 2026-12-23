"""The ``init.py`` of tests that type keys: the starter's Plugins and Agent
Permissions, with keys of the tests' own.

Nothing here reads a default key (``Plugin.keys``, ``CORE_KEYS``, the
starter's mounts, a Setting's default key table), so changing one breaks no
test. Bind here what a test types; a test about one binding binds it itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kelpye.interfaces import commands as core_commands
from kelpye.interfaces import core_defaults as core
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, PREFIX_HELP_KEY, VISIT_KEYS
from kelpye.interfaces.runtime.declaration import Runnable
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
from kelpye_core_plugins.annotations.interfaces import commands as annotations_commands
from kelpye_core_plugins.assistant import interfaces as assistant
from kelpye_core_plugins.assistant.interfaces import commands as assistant_commands
from kelpye_core_plugins.bufferline import interfaces as bufferline
from kelpye_core_plugins.bufferline.interfaces import commands as bufferline_commands
from kelpye_core_plugins.completion.interfaces import MENU, MenuAction
from kelpye_core_plugins.completion.interfaces.commands import completion
from kelpye_core_plugins.editing.interfaces import Unit
from kelpye_core_plugins.editing.interfaces import commands as editing_commands
from kelpye_core_plugins.evil.interfaces import EMACS, INSERT, NORMAL, OPERATOR_PENDING, VISUAL
from kelpye_core_plugins.evil.interfaces import commands as evil_commands
from kelpye_core_plugins.filedial import interfaces as filedial
from kelpye_core_plugins.filedial.implementations.picker import PARENT, DirPicker
from kelpye_core_plugins.filedial.interfaces import commands as filedial_commands
from kelpye_core_plugins.findandpick.implementations.pickers.search import SWITCH
from kelpye_core_plugins.findandpick.interfaces import RESULTS
from kelpye_core_plugins.findandpick.interfaces import commands as findandpick_commands
from kelpye_core_plugins.lang.interfaces import commands as lang_commands
from kelpye_core_plugins.notify.interfaces import TOASTS
from kelpye_core_plugins.notify.interfaces.commands import notify__click
from kelpye_core_plugins.repl import interfaces as repl
from kelpye_core_plugins.repl.interfaces import commands as repl_commands
from kelpye_core_plugins.terminal import interfaces as terminal
from kelpye_core_plugins.terminal.interfaces import commands as terminal_commands

type Target = Runnable[Any]


def binds(table: Mapping[str, Target]) -> tuple[KeyBind, ...]:
    return tuple(KeyBind(k, command) for k, command in table.items())


def move(motion: str, **args: Any) -> Target:
    return evil_commands.evil_move.with_args(motion=motion, **args)


def start(operator: str) -> Target:
    return evil_commands.evil_operator_start.with_args(operator=operator)


def apply(**args: Any) -> Target:
    return evil_commands.evil_operator_apply.with_args(**args)


def state(name: Any) -> Target:
    return evil_commands.evil_state_set.with_args(state=name.name)


def pointer() -> dict[str, Target]:
    return {k: evil_commands.evil__mouse.with_args(action=a) for k, a in (
        ("<mouse-1>", "click"), ("<mouse-1-drag>", "drag"), ("<double-mouse-1>", "word"),
        ("<triple-mouse-1>", "line"), ("<wheel-up>", "wheel-up"), ("<wheel-down>", "wheel-down"))}


INSERTING = KeyDefault(editing_commands.text_insert)
DIGITS: dict[str, Target] = {str(n): evil_commands.evil_argument_digit.with_args(digit=n) for n in range(10)}
MOTIONS = {
    "h": "left", "l": "right", "j": "down", "k": "up", "w": "word", "b": "back-word", "e": "word-end",
    "$": "line-end", "G": "buffer-end", ")": "sentence", "}": "paragraph", "f": "find", ";": "repeat-find",
    ",": "reverse-find", "H": "view-top", "M": "view-middle", "L": "view-bottom", "n": "search-next",
    "N": "search-prev", "*": "search-word",
}
OBJECTS: dict[str, dict[str, Any]] = {
    "w": {"object": "word"}, "(": {"object": "bracket", "char": "("}, '"': {"object": "quote", "char": '"'}}
CHAR_BACK: Target = editing_commands.delete.with_args(unit=Unit.CHAR, count=-1)

EVIL = (
    KeyOffer(None, *binds({
        **DIGITS, **{k: move(m) for k, m in MOTIONS.items()}, **pointer(),
        '"': evil_commands.evil_register_use, "d": start("delete"), "y": start("yank"), "c": start("change"),
        ">": start("shift-right"), "x": apply(operator="delete", motion="right"),
        "D": apply(operator="delete", motion="line-end"), "~": evil_commands.evil_char_case_toggle, "r": evil_commands.evil_char_replace,
        "i": evil_commands.evil_insert.with_args(at="here"), "a": evil_commands.evil_insert.with_args(at="after"),
        "A": evil_commands.evil_insert.with_args(at="line-end"),
        "o": evil_commands.evil_line_open.with_args(above=False), "O": evil_commands.evil_line_open.with_args(above=True),
        "v": evil_commands.evil_visual.with_args(kind="char"), "V": evil_commands.evil_visual.with_args(kind="line"),
        "p": evil_commands.evil_paste.with_args(after=True), "P": evil_commands.evil_paste.with_args(after=False),
        "J": evil_commands.evil_lines_join.with_args(spaces=True), "u": editing_commands.undo, "C-r": editing_commands.redo, ".": evil_commands.evil_repeat,
        "q": evil_commands.evil_macro_toggle, "@": evil_commands.evil_macro_execute, "m": evil_commands.evil_mark_set,
        "/": evil_commands.evil_search.with_args(backward=False), ":": evil_commands.evil_ex, "C-o": evil_commands.evil_jump.with_args(steps=-1),
        "ESC": evil_commands.evil__normal_escape, "C-z": state(EMACS),
    }), state=NORMAL),
    KeyOffer(None, *binds({
        **DIGITS, **{k: move(m, extend=True) for k, m in MOTIONS.items()}, **pointer(),
        **{f"i {k}": evil_commands.evil_visual_object_select.with_args(**o, inner=True) for k, o in OBJECTS.items()},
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
        **pointer(),
        "ESC": evil_commands.evil_normal, "RET": editing_commands.newline_insert, "TAB": editing_commands.indent_insert, "DEL": CHAR_BACK,
        "C-o": evil_commands.evil_normal_once,
        "<left>": editing_commands.move.with_args(unit=Unit.COLUMN, count=-1), "<right>": editing_commands.move.with_args(unit=Unit.COLUMN, count=1),
    }), INSERTING, state=INSERT),
    KeyOffer(None, *binds({
        "C-a": editing_commands.move.with_args(unit=Unit.LINE_START), "C-d": editing_commands.delete.with_args(unit=Unit.CHAR), "C-z": state(NORMAL),
    }), INSERTING, state=EMACS),
    KeyOffer(None, *binds({
        "RET": editing_commands.prompt_accept, "TAB": editing_commands.prompt_next, "ESC": evil_commands.evil_normal, "DEL": CHAR_BACK,
    }), INSERTING, at=PROMPT, state=INSERT),
    KeyOffer(None, *binds({
        "RET": editing_commands.prompt_accept, "ESC": editing_commands.prompt_cancel, "q": editing_commands.prompt_cancel, "j": editing_commands.prompt_next,
        "k": editing_commands.prompt_previous, "g g": editing_commands.prompt_select.with_args(index=0), "G": editing_commands.prompt_select.with_args(index=-1),
        **dict.fromkeys(("SPC", ":", "/", "@", "o", "O", "v", "V", "C-w", "C-z", "Z", "m", ".", "]"), editing_commands.ignore),
    }), at=PROMPT, state=NORMAL),
    KeyOffer(core.GOTO, *binds({
        "g": move("buffer-start"), "j": move("line-down"), "k": move("line-up"), "0": move("row-start"),
        "$": move("row-end"), "u": start("lower"), "U": start("upper"), "i": evil_commands.evil_insert.with_args(at="last-insert"),
    })),
)

TERMINAL_MOUSE_KEYS: dict[str, Target] = {
    **dict.fromkeys(pointer(), terminal_commands.terminal__mouse), "<mouse-1-release>": terminal_commands.terminal__mouse,
    "C-<mouse-1>": terminal_commands.terminal_link_open, "s-<mouse-1>": terminal_commands.terminal_link_open,
}
TERMINALS = (
    KeyOffer(core.OPEN, KeyBind("t", terminal_commands.terminal_new)),
    KeyOffer(None, *binds({**TERMINAL_MOUSE_KEYS, "M-x": core_commands.command_execute, "C-v": terminal_commands.terminal_paste}),
             KeyDefault(terminal_commands.terminal__input, keys="all"), at=terminal.TERMINAL_TYPE, state=terminal.TERMINAL),
    KeyOffer(None, *binds({
        **TERMINAL_MOUSE_KEYS,
        **dict.fromkeys(("i", "a", "I", "A", "o", "O", "q", "<insert>"), terminal_commands.terminal_copy_mode_stop),
        **dict.fromkeys(("v", "V", "d", "c", "x", "X", "D", "C", "s", "S", "R", "~", "J", "u", "C-r", "."),
                        terminal_commands.terminal__read_only),
        **dict.fromkeys(("p", "P", "C-v"), terminal_commands.terminal_paste),
        "r": terminal_commands.terminal_restart, "C-c": terminal_commands.terminal_copy, "RET": terminal_commands.terminal_link_open,
    }), at=terminal.TERMINAL_TYPE, state=NORMAL),
    KeyOffer(terminal.TERMINAL_ESCAPE, KeyBind("C-n", terminal_commands.terminal_copy_mode),
             KeyBind("C-q", terminal_commands.terminal_key_quote), KeyBind("g", terminal_commands.terminal_keys_send.with_args(keys="C-g")),
             *(KeyBind(k, terminal_commands.terminal_keys_send.with_args(keys=k)) for k in ("C-\\", "C-v", "M-x", "M-SPC"))),
)

ASSISTANTS = (
    KeyOffer(core.AGENTS, KeyBind("r", assistant_commands.assistant_rewind_pick), KeyBind("c", assistant_commands.assistant_context_pick)),
    KeyOffer(core.CTL_C, KeyBind("C-c", assistant_commands.assistant_submit), KeyBind("C-k", assistant_commands.assistant_cancel), at=assistant.ASSISTANT),
    KeyOffer(None, *binds({
        "RET": assistant_commands.assistant_submit, "M-RET": assistant_commands.assistant_submit_now, "S-RET": editing_commands.newline_insert, "C-j": editing_commands.newline_insert,
        "<up>": assistant_commands.assistant_input_recall.with_args(delta=-1), "<down>": assistant_commands.assistant_input_recall.with_args(delta=1),
        "ESC": assistant_commands.assistant_browse, "DEL": CHAR_BACK, "C-/": editing_commands.undo, "C-u": editing_commands.delete.with_args(unit=Unit.LINE_START),
        "C-e": editing_commands.move.with_args(unit=Unit.LINE_END), "<left>": editing_commands.move.with_args(unit=Unit.CHAR, count=-1),
    }), INSERTING, at=assistant.ASSISTANT, state=assistant.TYPING),
    KeyOffer(None, *binds({
        "RET": assistant_commands.assistant_entry_open, "TAB": assistant_commands.assistant_entry_toggle, "i": assistant_commands.assistant_type.with_args(at="here"),
        "a": assistant_commands.assistant_type.with_args(at="after"), "A": assistant_commands.assistant_type.with_args(at="end"),
    }), at=assistant.ASSISTANT, state=NORMAL),
    KeyOffer(None, *binds({
        "RET": assistant_commands.assistant_turn_goto, "TAB": assistant_commands.assistant_turn_toggle, "d": assistant_commands.assistant_turn_diff,
    }), at=assistant.BRANCHES),
)

ANNOTATING = (
    KeyOffer(annotations.ANNOTATIONS, KeyBind("m", annotations_commands.annotations_show)),
    KeyOffer(annotations.WALKTHROUGH_KEYS, KeyBind("s", annotations_commands.annotations_walkthrough_save),
             KeyBind("q", annotations_commands.annotations_walkthrough_stop)),
    KeyOffer(core.NEXT, KeyBind("a", annotations_commands.annotations_next)),
    KeyOffer(core.NEXT, KeyBind("w", annotations_commands.annotations_walkthrough_next), at=annotations.WALKTHROUGH),
    KeyOffer(core.PREVIOUS, KeyBind("w", annotations_commands.annotations_walkthrough_previous), at=annotations.WALKTHROUGH),
    KeyOffer(None, *binds({
        "RET": annotations_commands.annotations_walkthrough_goto, "<mouse-1>": annotations_commands.annotations_walkthrough_goto,
        "n": annotations_commands.annotations_walkthrough_next, "p": annotations_commands.annotations_walkthrough_previous, "q": annotations_commands.annotations_walkthrough_stop,
    }), at=annotations.OUTLINE),
    KeyOffer(None, KeyBind("q", annotations_commands.annotations_popup_close), KeyBind("RET", annotations_commands.annotations_ask), at=annotations.POPUP),
)

REPL = (
    KeyOffer(None, *binds({
        "RET": repl_commands.repl_console_submit, "TAB": repl_commands.repl_console_complete, "DEL": CHAR_BACK,
        **dict.fromkeys(("<up>", "C-p", "M-p"), repl_commands.repl_console_history_move.with_args(delta=-1)),
        **dict.fromkeys(("<down>", "C-n", "M-n"), repl_commands.repl_console_history_move.with_args(delta=1)),
    }), INSERTING, at=repl.REPL, state=repl.IPYTHON),
    KeyOffer(core.CTL_C, KeyBind("C-k", repl_commands.repl_eval_cancel), at=repl.REPL),
)

FILEDIAL = (
    KeyOffer(core.FILE, KeyBind("m", filedial_commands.filedial_file_move)),
    KeyOffer(core.PLAIN, KeyBind("M--", filedial_commands.filedial_dir_pick)),
    KeyOffer(core.TYPING, KeyBind("M--", filedial_commands.filedial_dir_pick)),
    KeyOffer(None, KeyBind("RET", filedial_commands.filedial__move_finish), KeyBind("M-x", editing_commands.ignore), KeyBind("TAB", editing_commands.ignore),
             at=filedial.MOVE_PATH),
    KeyOffer(None, *(KeyBind(k, filedial_commands.filedial__move_finish.with_args(accept=False)) for k in ("ESC", "q")),
             at=filedial.MOVE_PATH, state=NORMAL),
)

KEYS: tuple[KeyOffer, ...] = (
    *EVIL, *TERMINALS, *ASSISTANTS, *ANNOTATING, *REPL, *FILEDIAL,
    KeyOffer(None, KeyBind("M-x", core_commands.command_execute)),
    KeyOffer(None, KeyBind("q", editing_commands.view_close), at=SPECIAL),
    KeyOffer(None, KeyBind("<mouse-1>", notify__click), at=TOASTS),
    KeyOffer(None, KeyBind("<mouse-1>", bufferline_commands.bufferline__click), KeyBind("<mouse-2>", bufferline_commands.bufferline__close_click),
             at=bufferline.BUFFERLINE),
    KeyOffer(core.LEADER, KeyBind("/", findandpick_commands.findandpick_live_grep), KeyBind("*", findandpick_commands.findandpick_grep_word),
             KeyBind("'", findandpick_commands.findandpick_resume)),
    KeyOffer(core.FILE, KeyBind("f", findandpick_commands.findandpick_files), KeyBind("w", editing_commands.buffer_write)),
    KeyOffer(core.BUFFER, KeyBind("b", findandpick_commands.findandpick_buffers)),
    KeyOffer(core.HELP, KeyBind("a", findandpick_commands.findandpick_commands), KeyBind("b", findandpick_commands.findandpick_keymaps)),
    KeyOffer(core.NEXT, KeyBind("q", findandpick_commands.findandpick_result_next), at=RESULTS),
    KeyOffer(core.TYPING, KeyBind("C-n", completion)),
    KeyOffer(core.GOTO, KeyBind("d", lang_commands.lang_definition_goto)),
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
    api.values.set(VISIT_KEYS, {"C-c C-c": core_commands.visit_done.name, "C-c C-k": core_commands.visit_cancel.name})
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
