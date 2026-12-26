"""The bundled ``terminal`` Plugin's contract: terminal emulators on any Host.

A terminal is a ``TERMINAL`` Buffer the Plugin owns, named
``*terminal*``, ``*terminal<2>*``, ..., running a shell on a pseudo-terminal
(``Host.spawn_pty``) of the Host it was started on. Its screen is a Terminal
Embed (``ui/embed.py``) over the View; the Buffer's text is the screen and
scrollback as of the last time copy mode started. The View's title is
``<host>:<cwd> · <who> — <program title>``: first what kelpye knows, which
the program can't change: the Host, the last directory the shell reported
(``~`` for home), and who started it ("you", or the Agent Session's
label); then the title the program set, if any (sanitized: control
characters dropped, cut to ``MAX_TITLE``). Kelpye's part comes first so a
long program title can't push it out of a narrow tab.

Starting: ``terminal-new(host=None, cwd=None)`` runs ``terminal.shell`` (the
Host's login shell when empty) in ``cwd`` (``~`` expanded) on ``host``, by
default where a Console starts (``ConsoleStart``, ``console/interfaces``). The shell gets ``TERM=xterm-256color``,
``COLORTERM=truecolor`` and ``KELPYE_TERMINAL=<the Buffer's id>``
(``ui/visit.py``); on the local Host, ``EDITOR`` and ``VISUAL`` from
``terminal.editor`` when its program is on ``PATH``; then ``terminal.env``.
A local shell also inherits the core's ``KELPYE_SOCKET``, so ``kelpye
FILE`` there opens FILE beside the terminal (a Visit).
It goes to the new Buffer where ``ui.region`` says (the main area) and
returns its name. With ``terminal.shell_integration`` on, bash,
zsh and fish start through wrapper startup files that load the user's own
first, then report prompts, commands, exit codes and the working directory
(OSC 133 and OSC 7); the user's dotfiles are never edited.

The default terminals: ``terminal-default()`` goes to the one every Client
shares for the root a Console would start in (``ConsoleStart``); run in a
default terminal under ``console.start = effective``, that root is the
terminal's own, wherever its shell went since. It starts one there if none is
open, or its shell again, at that root, if it ended, and returns its name,
``default-terminal: <root>``. It takes the place of another root's where one
is shown; that one keeps running. ``ConsolePlacement`` (``console/interfaces``)
says where it goes otherwise. Run by the user from the live default terminal
of that root itself (from the prompt: when that is the main area's recent
View), it starts an ordinary terminal at the root instead, in the main area
(beside the default one when that is there), goes to it and returns its name;
a second run while that one starts returns the same name. An Agent Session's
run never starts another.

Directory: the Buffer's ``directory`` starts as the directory the shell
started in and follows the directory the program reports (OSC 7, through
``Buffers.set_directory``, on the same Host only), for the title, search
roots and ``BufferMoved``. What the program reports is
untrusted, so the Plugin's Settings (``SETTINGS``: ``shell``, ``env``,
clipboard policy ...) read at ``"directory"`` are resolved once, at the
directory the shell started in (``at=Location``), and are not read again
when the reported directory moves; ``r`` restarts with them resolved at the
directory it starts in. ``open_file_in`` is read at the View, when a link
opens.

View Types (a terminal is a ``CONSOLE``, ``console/interfaces``):

- ``LIVE_INPUT``: every key goes to the program (``terminal--input``, the
  Keymap's default taking every key) except C-g, which stays kelpye's quit,
  ``TERMINAL_KEYS``, and what ``init.py`` places there (the starter:
  ``M-SPC`` for the leader, ``C-\\`` for ``TERMINAL_ESCAPE``). ``M-x`` stays
  kelpye's command picker, as in every other Buffer; ``ESCAPE_KEYS``, after
  ``C-\\``, send such keys to the program (``C-\\ M-x``, ``C-\\ C-v``) or the next key
  whatever it is (``C-\\ C-q``), and enter copy mode (``C-\\ C-n``).
- evil's ``NORMAL``: copy mode, over the Buffer, read-only. Moving,
  searching and yanking work as anywhere; ``COPY_MODE_KEYS`` override the
  rest. The program keeps running and its screen keeps updating in other
  Views. Dragging, double-clicking or triple-clicking in ``LIVE_INPUT`` starts
  it with that text selected, unless the program asked for the mouse.

Lifetime: closing a View leaves the shell running. Closing the Buffer kills
the shell's session. Its ``Buffers.guard_close`` reason is "<job> is
running" when ``PtyProcess.foreground`` says a job is running, or "a job may
be running" when it can't tell, so ``buffer-kill`` and every other closer
ask first; an idle shell closes without a question. When the shell exits, or its Host's
connection is lost, the screen stays with a final line saying so, the View
goes to copy mode, and ``r`` (``terminal-restart``) starts a new shell in the
last directory the shell reported.

What the program sends is untrusted. Clipboard writes and reads use the
Client's clipboard, at most ``MAX_CLIPBOARD_BYTES``, and follow
``terminal.clipboard_write`` and ``terminal.clipboard_read`` (a prompt names
the Host; cancelling it refuses); links open only by a user command (see
"Links" below); titles are sanitized and cut to ``MAX_TITLE``; only replies to harmless
queries (device attributes, cursor position, mode and colour queries) are
sent back. A question a program causes (a clipboard read or write under
"prompt") appears whenever the program chooses, so "no" is selected first
and the user must choose "allow". In a terminal an Agent Session started or
sent input to (any of the ways below), clipboard reads also follow that
Agent Permission ``agent-read-clipboard``, whichever is stricter, since what
the agent ran could hand the clipboard back to it.

Links: ``C-<mouse-1>`` or ``s-<mouse-1>`` (Qt on macOS swaps Cmd and Ctrl,
so binding both covers both platforms), in either View Type, or ``RET`` in
copy mode, runs ``terminal-link-open`` on what is under it. These keys are
bound, so they are resolved before ``terminal--mouse`` and never reach a
program that asked for the mouse. A link is an OSC 8 hyperlink, else the
token of plain text under the cell, read as ``resolve_link`` reads it
(``terminal/interfaces/links.py``):

- http and https open in the user's browser (``browser-open``) after a
  confirmation showing the target; other schemes are refused.
- A file opens as a Buffer on the terminal's Host, at ``path:line:col``
  if given, placed by ``terminal.open_file_in``, or the View already
  showing it in this Layout is focused. A missing file or a directory
  opens nothing (FileNotFoundError, IsADirectoryError); no Buffer is made.
- A relative plain path resolves against the directory the shell last
  reported (OSC 7), else the one it started in. ``file://`` links naming
  another machine are refused, and so is every file link while the
  reported directory names one (a host other than empty, ``localhost`` or
  this Host's own name): its paths aren't on this Host.
- Plain paths and OSC 8 file links whose text names their target (a
  path-component suffix of it) open without a question, the target shown
  in the Echo Area. Any other OSC 8 file link is confirmed first,
  answered by the user only.

Copying (``terminal-copy``, ``C-c`` in copy mode) puts the selected text on
the Client's clipboard, line breaks as drawn, and goes back to the program;
with nothing selected it only goes back. In ``LIVE_INPUT`` nothing is selected,
so ``C-c`` there always reaches the program (interrupt).

Pasting (``terminal-paste``, ``C-v`` in either View Type) sends the Client's clipboard, newlines as
``\r``, bracketed if the program asked; a multi-line paste into a program
that didn't ask is confirmed first.

A refused Command raises an error; a refused Agent Tool returns an error
result.

Agent Tools, each its own Agent Permission (``runtime/agent_permissions.py``). Without
``terminal``, a tool uses its Agent Session's own terminal, started on first
use and labelled with the session; it ends with the session, its Buffer kept.
``terminal`` names any terminal Buffer, the user's included.

- ``agent-terminal-run`` (``command``, ``terminal``?, ``cwd``?,
  ``timeout``? seconds, default 60, at most 600): types ``command`` at the
  prompt and waits for it to finish. JSON ``{"terminal", "host", "cwd",
  "command", "status": "exited" | "timeout", "exit_code", "output",
  "cut", "duration_ms", "untrusted": true}``. ``output`` is the command's
  output as plain text, cut from the front past ``terminal.agent_output_max``
  characters (``cut`` says how many went). On timeout the command keeps
  running. Refused while a command is running, for a ``command`` with
  control characters other than newline (``\r`` and NUL included),
  without shell integration, and while ``PtyProcess.foreground`` says a job
  holds the terminal (prompt marks are output a program can forge, so the
  command is only typed when the shell itself is reading).
- ``agent-terminal-history-get`` (``terminal``?, ``limit``? default 50, at most
  ``MAX_HISTORY``, ``since``? record id): ``{"records": [...], "untrusted": true}``, the
  newest ``limit`` ``CommandRecord``s with ids after ``since``, oldest
  first; ``output_lines`` as ``[first, last]`` or null. Refused without
  shell integration.
- ``agent-terminal-keys-send`` (``terminal``?, exactly one of ``keys`` in
  Emacs notation or ``text``): sends them as the user's keys would.
  ``{"running": bool | null}``, ``Foreground.busy`` after sending.
- ``agent-terminal-screen-read`` (``terminal``?, ``scrollback``? lines, at
  most 2000): ``{"lines", "cursor", "cols", "rows", "alt_screen",
  "running", "exit_code", "untrusted": true}``.

Every Command and Agent Tool is configured only through ``agent.permissions``,
like any other; the Plugin adds no rules of its own.

Requests: the Plugin answers ``CommandOutput`` for its terminals, so other
Plugins can point at a command's output (the annotations Plugin does).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar, Literal

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.runtime.provider import BufferRequest
from kelpye.interfaces.text.text import Range
from kelpye.interfaces.text.buffer_type import CONSOLE, BufferType
from kelpye.interfaces.ui.keymap import KeyBindGroup
from kelpye.interfaces.ui.view import PLACEMENTS, Placement

PLUGIN = "terminal"
TERMINAL = BufferType(
    "terminal", "Terminal", parent=CONSOLE,
    doc="A terminal emulator; its text is the screen and scrollback as of the last copy mode.",
)
TERMINAL_ESCAPE = KeyBindGroup("terminal-escape", "terminal escape",
                           "Keys after C-\\ in a terminal: copy mode, and keys kelpye would take sent to the program.")


AGENT_RUN = "agent-terminal-run"
AGENT_HISTORY = "agent-terminal-history-get"
AGENT_SEND_KEYS = "agent-terminal-keys-send"
AGENT_READ_SCREEN = "agent-terminal-screen-read"

MAX_HISTORY = 1000  # CommandRecords kept per terminal
MAX_SCROLLBACK_BYTES = 16 * 1024 * 1024  # per terminal, whatever terminal.scrollback_lines says
MAX_TITLE = 256
MAX_CLIPBOARD_BYTES = 1024 * 1024  # OSC 52 text, either way

@dataclass(frozen=True, slots=True)
class CommandRecord:
    """One command a shell reported running (``agent-terminal-history-get``).

    ``exit_code`` is None while it runs. ``output_lines`` is the
    [first, last) range of its output in the terminal's scrollback, or None
    once that has scrolled away. ``command`` and ``cwd`` are what the shell
    reported: untrusted.
    """

    id: int
    terminal: str
    host: str
    cwd: str | None
    command: str
    started_ms: int  # Unix time
    duration_ms: int | None
    exit_code: int | None
    output_lines: tuple[int, int] | None


@dataclass(frozen=True, slots=True)
class CommandSpan:
    """A command's record and where its output is in the terminal Buffer's
    text, as of the last copy mode: lines [first, last) of the scrollback,
    or the command's own line when it wrote nothing. ``range`` is None while
    that text doesn't hold it (copy mode hasn't started since it ran, or it
    has scrolled away)."""

    record: CommandRecord
    range: Range | None


@dataclass(frozen=True, kw_only=True)
class CommandOutput(BufferRequest[CommandSpan]):
    """The command whose ``CommandRecord.id`` is ``command`` in the terminal
    ``buffer``; no Answer when there is none."""

    name: ClassVar[str] = "terminal-command-output"
    command: int


type Permission = Literal["allow", "prompt", "deny"]


def _permission(value: object) -> Permission:
    if value not in ("allow", "prompt", "deny"):
        raise ValueError(f"must be allow, prompt or deny, not {value!r}")
    return value  # type: ignore[return-value]


def _placement(value: object) -> Placement:
    if value not in PLACEMENTS:
        raise ValueError(f"must be one of {', '.join(PLACEMENTS)}, not {value!r}")
    return value  # type: ignore[return-value]


def _argv(value: object) -> tuple[str, ...]:
    if (not isinstance(value, (list, tuple)) or not all(isinstance(a, str) and "\0" not in a for a in value)
            or (value and not value[0])):
        raise ValueError("a list of strings without NUL, the program's name first")
    return tuple(value)


def _env(value: object) -> Mapping[str, str]:
    if not isinstance(value, Mapping) or not all(
        isinstance(k, str) and k and "=" not in k and "\0" not in k and isinstance(v, str) and "\0" not in v
        for k, v in value.items()
    ):
        raise ValueError("a table of NAME = value strings, without NUL or = in names")
    return dict(value)


def _bounded(lo: int, hi: int):  # noqa: ANN202
    def check(value: object) -> int:
        if type(value) is not int or not lo <= value <= hi:
            raise ValueError(f"an integer in {lo}..{hi}")
        return value

    return check


# Every Setting is the user's alone (user_only: no config file sets it). Those
# read at "directory" are read once, at the directory a shell starts in (see
# the module docstring), so they may be set per Host or start directory with
# ``api.in_scope(directory(host, path))``; a nearer value replaces a wider one,
# mappings included. A directory the program reports later (OSC 7) never
# changes them.
SHELL: Setting[tuple[str, ...]] = Setting(
    f"{PLUGIN}.shell", tuple, (), "The shell's argv; empty for the Host's login shell.",
    read_at="directory", user_only=True, validate=_argv)
ENV: Setting[Mapping[str, str]] = Setting(
    f"{PLUGIN}.env", dict, {}, "Environment variables added for the shell.",
    read_at="directory", user_only=True, validate=_env)
SHELL_INTEGRATION: Setting[bool] = Setting(
    f"{PLUGIN}.shell_integration", bool, True,
    "Report prompts, commands and exit codes from bash, zsh and fish, for history and agent tools.",
    read_at="directory", user_only=True)
CLIPBOARD_WRITE: Setting[Permission] = Setting(
    f"{PLUGIN}.clipboard_write", str, "allow", "Whether programs may set the clipboard (OSC 52).",
    read_at="directory", user_only=True, validate=_permission)
CLIPBOARD_READ: Setting[Permission] = Setting(
    f"{PLUGIN}.clipboard_read", str, "prompt", "Whether programs may read the clipboard (OSC 52).",
    read_at="directory", user_only=True, validate=_permission)
SCROLLBACK_LINES: Setting[int] = Setting(
    f"{PLUGIN}.scrollback_lines", int, 10_000, "Lines kept above the screen.",
    read_at="directory", user_only=True, validate=_bounded(0, 1_000_000))
AGENT_OUTPUT_MAX: Setting[int] = Setting(
    f"{PLUGIN}.agent_output_max", int, 20_000, "Characters of output agent-terminal-run returns.",
    read_at="directory", user_only=True, validate=_bounded(1, 1_000_000))
EDITOR: Setting[str] = Setting(
    f"{PLUGIN}.editor", str, "kelpye --wait",
    "EDITOR and VISUAL for a local shell, so git and others edit in this window (a Visit with wait); set "
    "only when its program is on PATH. Empty: leave them alone. terminal.env and the shell's own startup "
    "files override it.",
    read_at="directory", user_only=True)
OPEN_FILE_IN: Setting[Placement] = Setting(
    f"{PLUGIN}.open_file_in", str, "tab",
    "Where terminal-link-open opens a file, relative to the terminal's View (Layout.place): tab (a new tab of "
    "a TABBED Container around that View, not a bufferline tab), replace (in that View), other (another "
    "View), or a new View right, below, left or above. A file already shown in this Layout is focused there "
    "instead.",
    read_at="view", user_only=True, validate=_placement)

SETTINGS = (SHELL, ENV, EDITOR, SHELL_INTEGRATION, CLIPBOARD_WRITE, CLIPBOARD_READ, SCROLLBACK_LINES,
            AGENT_OUTPUT_MAX, OPEN_FILE_IN)
