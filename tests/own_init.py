"""The ``init.py`` of tests that type keys: the starter's Plugins and Agent
Permissions, with keys of the tests' own.

Nothing here reads a default key (``Plugin.keys``, ``CORE_KEYS``, the
starter's groups' places, a Setting's default key table), so changing one breaks no
test. Bind here what a test types; a test about one binding binds it itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kelpye.interfaces import commands as core_commands
from kelpye.interfaces import core_defaults as core
from kelpye.interfaces.config.scope import GLOBAL
from kelpye.interfaces.core_settings import AGENT_PERMISSIONS, PREFIX_HELP_KEY, VISIT_KEYS
from kelpye.interfaces.runtime.declaration import Runnable
from kelpye.interfaces.runtime.plugin import KeyDefault, KeyOffer, UserApi
from kelpye.interfaces.text.buffer_type import CONSOLE, PROMPT, SPECIAL
from kelpye.interfaces.ui.keymap import KeyBind
from kelpye.interfaces.ui.view_type import LIVE_INPUT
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
from kelpye_core_plugins.console.interfaces import commands as console_commands
from kelpye.interfaces.ui.console import Caret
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
    }), scope=NORMAL),
    KeyOffer(None, *binds({
        **DIGITS, **{k: move(m, extend=True) for k, m in MOTIONS.items()}, **pointer(),
        **{f"i {k}": evil_commands.evil_visual_object_select.with_args(**o, inner=True) for k, o in OBJECTS.items()},
        "d": apply(operator="delete", motion="selection"), "y": apply(operator="yank", motion="selection"),
        "c": apply(operator="change", motion="selection"), "ESC": state(NORMAL),
    }), scope=VISUAL),
    KeyOffer(None, *binds({
        **DIGITS, **{k: apply(motion=m) for k, m in MOTIONS.items()},
        **{f"i {k}": apply(**o, inner=True) for k, o in OBJECTS.items()},
        **{f"a {k}": apply(**o, inner=False) for k, o in OBJECTS.items()},
        **dict.fromkeys(("d", "y", "c", ">", "u"), apply(motion="line")), "ESC": state(NORMAL),
    }), scope=OPERATOR_PENDING),
    KeyOffer(None, *binds({
        **pointer(),
        "ESC": evil_commands.evil_normal, "RET": editing_commands.newline_insert, "TAB": editing_commands.indent_insert, "DEL": CHAR_BACK,
        "C-o": evil_commands.evil_normal_once,
        "<left>": editing_commands.move.with_args(unit=Unit.COLUMN, count=-1), "<right>": editing_commands.move.with_args(unit=Unit.COLUMN, count=1),
    }), INSERTING, scope=INSERT),
    KeyOffer(None, *binds({
        "C-a": editing_commands.move.with_args(unit=Unit.LINE_START), "C-d": editing_commands.delete.with_args(unit=Unit.CHAR), "C-z": state(NORMAL),
    }), INSERTING, scope=EMACS),
    KeyOffer(None, *binds({
        "RET": editing_commands.prompt_accept, "TAB": editing_commands.prompt_next, "ESC": evil_commands.evil_normal, "DEL": CHAR_BACK,
    }), INSERTING, scope=PROMPT & INSERT),
    KeyOffer(None, *binds({
        "RET": editing_commands.prompt_accept, "ESC": editing_commands.prompt_cancel, "q": editing_commands.prompt_cancel, "j": editing_commands.prompt_next,
        "k": editing_commands.prompt_previous, "g g": editing_commands.prompt_select.with_args(index=0), "G": editing_commands.prompt_select.with_args(index=-1),
        **dict.fromkeys(("SPC", ":", "/", "@", "o", "O", "v", "V", "C-w", "C-z", "Z", "m", ".", "]"), editing_commands.ignore),
    }), scope=PROMPT & NORMAL),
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
             KeyDefault(terminal_commands.terminal__input, keys="all"),
             scope=terminal.TERMINAL & LIVE_INPUT),
    KeyOffer(None, *binds({
        **TERMINAL_MOUSE_KEYS,
        **dict.fromkeys(("v", "V", "d", "c", "x", "X", "D", "C", "s", "S", "R", "~", "J", "u", "C-r", "."),
                        terminal_commands.terminal__read_only),
        **dict.fromkeys(("p", "P", "C-v"), terminal_commands.terminal_paste),
        "r": terminal_commands.terminal_restart, "C-c": terminal_commands.terminal_copy, "RET": terminal_commands.terminal_link_open,
    }), scope=terminal.TERMINAL & NORMAL),
    KeyOffer(terminal.TERMINAL_ESCAPE, KeyBind("C-n", console_commands.console_browse),
             KeyBind("C-q", terminal_commands.terminal_key_quote), KeyBind("g", terminal_commands.terminal_keys_send.with_args(keys="C-g")),
             *(KeyBind(k, terminal_commands.terminal_keys_send.with_args(keys=k)) for k in ("C-\\", "C-v", "M-x", "M-SPC"))),
)

CONSOLES = (
    KeyOffer(None, *binds({
        "ESC": console_commands.console_browse, "DEL": CHAR_BACK, "C-/": editing_commands.undo, "C-u": editing_commands.delete.with_args(unit=Unit.LINE_START),
        "C-e": editing_commands.move.with_args(unit=Unit.LINE_END), "<left>": editing_commands.move.with_args(unit=Unit.CHAR, count=-1),
        "<mouse-1>": console_commands.console__mouse.with_args(action="click"), "<mouse-1-drag>": console_commands.console__mouse.with_args(action="drag"),
    }), INSERTING, scope=CONSOLE & LIVE_INPUT),
    KeyOffer(None, *binds({
        **dict.fromkeys(("i", "I", "<insert>"), console_commands.console_type.with_args(at=Caret.HERE)),
        "a": console_commands.console_type.with_args(at=Caret.AFTER),
        **dict.fromkeys(("A", "o", "O", "q"), console_commands.console_type.with_args(at=Caret.END)),
        "p": console_commands.console_paste.with_args(after=True), "P": console_commands.console_paste.with_args(after=False),
        "C-v": console_commands.console_paste.with_args(clipboard=True),
    }), scope=CONSOLE & NORMAL),
)

ASSISTANTS = (
    KeyOffer(core.AGENTS, KeyBind("r", assistant_commands.assistant_rewind_pick), KeyBind("c", assistant_commands.assistant_context_pick)),
    KeyOffer(core.CTL_C, KeyBind("C-c", assistant_commands.assistant_submit), KeyBind("C-k", assistant_commands.assistant_cancel), scope=assistant.ASSISTANT),
    KeyOffer(None, *binds({
        "RET": assistant_commands.assistant_submit, "M-RET": assistant_commands.assistant_submit_now, "S-RET": editing_commands.newline_insert, "C-j": editing_commands.newline_insert,
        "<up>": assistant_commands.assistant_input_recall.with_args(delta=-1), "<down>": assistant_commands.assistant_input_recall.with_args(delta=1),
    }), scope=assistant.ASSISTANT & LIVE_INPUT),
    KeyOffer(None, *binds({
        "RET": assistant_commands.assistant_entry_open, "TAB": assistant_commands.assistant_entry_toggle, 
    }), scope=assistant.ASSISTANT & NORMAL),
    KeyOffer(None, *binds({
        "RET": assistant_commands.assistant_turn_goto, "TAB": assistant_commands.assistant_turn_toggle, "d": assistant_commands.assistant_turn_diff,
    }), scope=assistant.BRANCHES),
)

ANNOTATING = (
    KeyOffer(annotations.ANNOTATIONS, KeyBind("m", annotations_commands.annotations_show)),
    KeyOffer(annotations.WALKTHROUGH_KEYS, KeyBind("s", annotations_commands.annotations_walkthrough_save),
             KeyBind("q", annotations_commands.annotations_walkthrough_stop)),
    KeyOffer(core.NEXT, KeyBind("a", annotations_commands.annotations_next)),
    KeyOffer(core.NEXT, KeyBind("w", annotations_commands.annotations_walkthrough_next), scope=annotations.WALKTHROUGH),
    KeyOffer(core.PREVIOUS, KeyBind("w", annotations_commands.annotations_walkthrough_previous),
             scope=annotations.WALKTHROUGH),
    KeyOffer(None, *binds({
        "RET": annotations_commands.annotations_walkthrough_goto, "<mouse-1>": annotations_commands.annotations_walkthrough_goto,
        "n": annotations_commands.annotations_walkthrough_next, "p": annotations_commands.annotations_walkthrough_previous, "q": annotations_commands.annotations_walkthrough_stop,
    }), scope=annotations.OUTLINE),
    KeyOffer(None, KeyBind("q", annotations_commands.annotations_popup_close), KeyBind("RET", annotations_commands.annotations_ask), scope=annotations.POPUP),
)

REPL = (
    KeyOffer(None, *binds({
        "RET": repl_commands.repl_console_submit, "TAB": repl_commands.repl_console_complete,
        **dict.fromkeys(("<up>", "C-p", "M-p"), repl_commands.repl_console_history_move.with_args(delta=-1)),
        **dict.fromkeys(("<down>", "C-n", "M-n"), repl_commands.repl_console_history_move.with_args(delta=1)),
    }), scope=repl.REPL & LIVE_INPUT),
    KeyOffer(core.CTL_C, KeyBind("C-k", repl_commands.repl_eval_cancel), scope=repl.REPL),
)

FILEDIAL = (
    KeyOffer(core.FILE, KeyBind("m", filedial_commands.filedial_file_move)),
    KeyOffer(core.PLAIN, KeyBind("M--", filedial_commands.filedial_dir_pick)),
    KeyOffer(core.TYPING, KeyBind("M--", filedial_commands.filedial_dir_pick)),
    KeyOffer(None, KeyBind("RET", filedial_commands.filedial__move_finish), KeyBind("M-x", editing_commands.ignore), KeyBind("TAB", editing_commands.ignore),
             scope=filedial.MOVE_PATH),
    KeyOffer(None, *(KeyBind(k, filedial_commands.filedial__move_finish.with_args(accept=False)) for k in ("ESC", "q")),
             scope=filedial.MOVE_PATH & NORMAL),
)

KEYS: tuple[KeyOffer, ...] = (
    *EVIL, *CONSOLES, *TERMINALS, *ASSISTANTS, *ANNOTATING, *REPL, *FILEDIAL,
    KeyOffer(None, KeyBind("M-x", core_commands.command_execute)),
    KeyOffer(None, KeyBind("q", editing_commands.view_close), scope=SPECIAL),
    KeyOffer(None, KeyBind("<mouse-1>", notify__click), scope=TOASTS),
    KeyOffer(None, KeyBind("<mouse-1>", bufferline_commands.bufferline__click), KeyBind("<mouse-2>", bufferline_commands.bufferline__close_click),
             scope=bufferline.BUFFERLINE),
    KeyOffer(core.LEADER, KeyBind("/", findandpick_commands.findandpick_live_grep), KeyBind("*", findandpick_commands.findandpick_grep_word),
             KeyBind("'", findandpick_commands.findandpick_resume)),
    KeyOffer(core.FILE, KeyBind("f", findandpick_commands.findandpick_files), KeyBind("w", editing_commands.buffer_write)),
    KeyOffer(core.BUFFER, KeyBind("b", findandpick_commands.findandpick_buffers)),
    KeyOffer(core.HELP, KeyBind("a", findandpick_commands.findandpick_commands), KeyBind("b", findandpick_commands.findandpick_keymaps)),
    KeyOffer(core.NEXT, KeyBind("q", findandpick_commands.findandpick_result_next), scope=RESULTS),
    KeyOffer(core.TYPING, KeyBind("C-n", completion)),
    KeyOffer(core.GOTO, KeyBind("d", lang_commands.lang_definition_goto)),
)


def bind(api: UserApi, *offers: KeyOffer) -> None:
    """Bind ``offers`` as config code would, without ``bind_keys``, which binds the core's defaults too."""
    for offer in offers:
        scoped = api.in_scope(offer.scope)
        keymap = scoped.keymap if offer.group is None else scoped.in_group(offer.group)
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
    api.enable(FindAndPickPlugin, keys={GLOBAL: {
        "TAB": "mark", "C-q": "export", "C-v": "vsplit", "C-s": "split", "C-SPC": "refine", "C-n": "next",
        "C-p": "previous", "C-j": "next", "C-k": "previous", "C-u": "preview-up", "C-d": "preview-down"}})
    api.configure(BuffersPicker, keys={NORMAL: {"d d": "kill"}})
    for picker in (FilesPicker, LiveGrepPicker, GrepWordPicker):
        api.configure(picker, keys={GLOBAL: {"M-w": SWITCH}})
    api.configure(WorkspacesPicker, keys={NORMAL: {"s": "select"}, INSERT: {"M-s": "select"}})
    api.configure(DirPicker, keys={GLOBAL: {"M--": PARENT}})
    api.configure(ExportKeys, keys={GLOBAL: {"RET": "goto"}})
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
    modal = api.in_scope(NORMAL | VISUAL).keymap
    modal.bind(KeyBind("SPC", core.LEADER), KeyBind("]", core.NEXT), KeyBind("[", core.PREVIOUS), KeyBind("g", core.GOTO))
    modal.include(core.PLAIN)
    api.in_scope(INSERT).keymap.include(core.TYPING)
    api.keymap.bind(KeyBind("C-h", core.HELP), KeyBind("C-c", core.CTL_C))
    api.in_scope(PROMPT).keymap.hide("M--")  # a prompt takes typing
    api.in_scope(terminal.TERMINAL & LIVE_INPUT).keymap.bind(KeyBind("C-\\", terminal.TERMINAL_ESCAPE))
    api.in_group(core.LEADER).bind(
        KeyBind("f", core.FILE), KeyBind("b", core.BUFFER), KeyBind("h", core.HELP), KeyBind("o", core.OPEN),
        KeyBind("a", core.AGENTS))
    api.in_group(core.AGENTS).bind(
        KeyBind("m", annotations.ANNOTATIONS), KeyBind("w", annotations.WALKTHROUGH_KEYS))
    api.values.update(AGENT_PERMISSIONS, core.CORE_AGENT_PERMISSIONS)
    for plugin in starter.PLUGINS:
        api.values.update(AGENT_PERMISSIONS, plugin.agent_permissions)
