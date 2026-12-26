"""The terminal Plugin's Command declarations."""

from __future__ import annotations

from kelpye.interfaces.runtime.declaration import abstract_command


@abstract_command("terminal-new", label="terminal")
def terminal_new(host: str | None = None, cwd: str | None = None) -> str:
    """Start a terminal running ``terminal.shell`` on ``host`` in ``cwd``
    (default: as ``console.start`` says, this Buffer's Workspace, else the
    Current one, else home), go to it and return its name."""
    ...


@abstract_command("terminal-default", label="default terminal")
def terminal_default() -> str:
    """Go to the default terminal of this Buffer's Workspace (as
    ``console.start`` says), starting it (or its ended shell) there if
    needed, and return its name. It takes the place of another Workspace's,
    else opens in the main area, or in the bottom dock while the main area
    shows a file or other text.

    Run by the user from that Workspace's own default terminal while its
    shell is live, it starts an ordinary terminal at the Workspace's root
    instead, in the main area (beside the default terminal when that is
    there), goes to it and returns its name. Under ``effective`` a default
    terminal's Workspace stays its own wherever its shell went. From the
    prompt, the View that counts is the main area's recent one. Run by an
    Agent Session, or without a Client, it never starts another."""
    ...


@abstract_command("terminal--input", label="to the program", internal=True)
def terminal__input(text: str | None = None, terminal: str | None = None) -> None:
    """Send the key pressed, the text typed, or ``text``, to the terminal's program."""


@abstract_command("terminal-keys-send", label="send key")
def terminal_keys_send(keys: str, terminal: str | None = None) -> None:
    """Send ``keys`` (Emacs notation, e.g. ``C-c``) to the terminal's
    program, C-g included."""


@abstract_command("terminal-key-quote", label="send next key")
def terminal_key_quote(terminal: str | None = None) -> None:
    """Send the next key typed to the terminal's program as it is, even one kelpye binds
    (C-h, M-SPC); C-g still quits."""


@abstract_command("terminal-paste", label="paste to the program")
def terminal_paste(terminal: str | None = None) -> None:
    """Send the clipboard to the program, bracketed if it asked; a
    multi-line paste into a program that didn't ask is confirmed first."""


@abstract_command("terminal-copy", label="copy")
def terminal_copy() -> None:
    """Copy the selected text to the clipboard and go back to the terminal;
    with nothing selected, only go back."""


@abstract_command("terminal-restart", label="restart shell")
def terminal_restart() -> None:
    """Start a new shell in the last directory the old one reported. Refused while one runs."""


@abstract_command("terminal--read-only", label="read-only", internal=True)
def terminal__read_only() -> None:
    """Say that copy mode is read-only."""


@abstract_command("terminal-link-open", label="open link")
def terminal_link_open(row: int | None = None, col: int | None = None, terminal: str | None = None) -> str:
    """Open the link at a terminal cell and return its target ("" if
    declined): ``row``/``col`` on the live screen as
    ``agent-terminal-screen-read`` counts them, else the cell clicked,
    else point in copy mode. http(s) runs ``browser-open`` after a
    confirmation; a file opens as a Buffer on the terminal's Host, placed
    by ``terminal.open_file_in``.

    ``terminal`` names the terminal's Buffer, else it is the clicked View's
    for a mouse key, else the run's View. ``row`` and ``col``, both or
    neither, are 0-based. Copy mode reads the screen as of when it started:
    an OSC 8 link there raises ValueError when the screen has changed on
    that row. A soft-wrapped link is read whole. A refusal raises
    ValueError; nothing opens and no Buffer is made."""
    ...


@abstract_command("terminal--mouse", label="mouse", internal=True)
def terminal__mouse() -> None:
    """A mouse key: to the program if it asked for the mouse, else select or scroll in copy mode,
    which a drag, a double or triple click, or the wheel starts."""
