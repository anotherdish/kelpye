"""vim registers, kept in memory for the life of the core (ADR 0016).

The unnamed register follows the system clipboard when ``evil.clipboard``
is ``"unnamedplus"``: writes go to the clipboard too, and a read takes the
clipboard's text unless it is what evil last wrote there.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from kelpye.interfaces.config.scope import DEFAULT, USER
from kelpye.interfaces.plugins.evil import RegisterChanged, RegisterValue, register_names

GLOBAL = (USER, DEFAULT)

NAMES = frozenset(register_names()) | frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
READ_ONLY = frozenset("/:.%")
CLIPBOARD = frozenset("+*")
MAX_TEXT = 16 * 1024 * 1024


def check_name(name: str) -> str:
    if name not in NAMES:
        raise ValueError(f"no register {name!r}")
    return name


def clipboard_text(value: RegisterValue) -> str:
    text = value.text
    return text + "\n" if value.kind == "line" and not text.endswith("\n") else text


def from_clipboard(text: str, writer: str = "clipboard") -> RegisterValue:
    if text.endswith("\n"):
        return RegisterValue((text[:-1],), "line", writer, "clipboard")
    return RegisterValue((text,), "char", writer, "clipboard")


class Registers:
    """The register half of the ``evil`` Service (``EvilService``).
    ``emit`` publishes ``RegisterChanged``; ``read_only`` supplies ``/ : . %``."""

    def __init__(self, emit: Callable[[RegisterChanged], None]) -> None:
        self._values: dict[str, RegisterValue] = {}
        self._emit = emit
        self.read_only: dict[str, Callable[[], str | None]] = {}
        self.last_clipboard: str | None = None  # what evil last put on the clipboard

    # --- Evil Service -------------------------------------------------------------------

    def register(self, name: str) -> RegisterValue | None:
        check_name(name)
        if name in READ_ONLY:
            get = self.read_only.get(name)
            text = get() if get is not None else None
            return RegisterValue((text,), "char", "evil", "set") if text is not None else None
        if name in CLIPBOARD:
            name = '"'
        return self._values.get(name.lower())

    def set_register(self, name: str, value: RegisterValue) -> None:
        check_name(name)
        if name in READ_ONLY:
            raise ValueError(f"register {name!r} is read-only")
        if sum(len(t) for t in value.texts) > MAX_TEXT:
            raise ValueError("register text too large")
        if name == "_":
            return
        if name.isupper():
            old = self._values.get(name.lower())
            if old is not None:
                kind = "line" if "line" in (old.kind, value.kind) else "char"
                joined = (old.text + ("\n" if kind == "line" else "") + value.text,)
                value = RegisterValue(joined, kind, value.writer, value.origin)
            name = name.lower()
        if name in CLIPBOARD:
            name = '"'
        self._values[name] = value
        self._emit(RegisterChanged(scope=GLOBAL, name=name, kind=value.kind, origin=value.origin))

    def registers(self) -> Mapping[str, RegisterValue]:
        out = dict(self._values)
        for name in READ_ONLY:
            v = self.register(name)
            if v is not None:
                out[name] = v
        return out

    def clear_register(self, name: str) -> None:
        check_name(name)
        if name in READ_ONLY:
            raise ValueError(f"register {name!r} is read-only")
        self._values.pop('"' if name in CLIPBOARD else name.lower(), None)

    # --- vim's rules for yanks and deletes ----------------------------------------------

    def store(self, name: str | None, value: RegisterValue) -> None:
        """Write the result of a yank or delete: into ``name`` if given,
        else the unnamed register plus ``0`` (yank) or ``1``-``9`` / ``-``
        (delete)."""
        if name == "_":
            return
        if name is not None and name not in '"+*':
            self.set_register(name, value)
            self._values['"'] = self._values[name.lower()]
            return
        self._values['"'] = value
        if value.origin == "yank":
            self._values["0"] = value
        elif value.kind == "line" or any("\n" in t for t in value.texts):
            for i in range(9, 1, -1):
                prev = self._values.get(str(i - 1))
                if prev is not None:
                    self._values[str(i)] = prev
            self._values["1"] = value
        else:
            self._values["-"] = value
        self._emit(RegisterChanged(scope=GLOBAL, name='"', kind=value.kind, origin=value.origin))

    def adopt_clipboard(self, text: str | None) -> RegisterValue | None:
        """The unnamed register after a clipboard read: the stored value if
        the clipboard holds what evil wrote, else the clipboard's text."""
        stored = self._values.get('"')
        if text is None or text == self.last_clipboard:
            return stored
        value = from_clipboard(text)
        self._values['"'] = value
        self.last_clipboard = text
        return value
