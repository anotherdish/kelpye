"""The ``evil`` Service: a small facade over ``EvilState``'s registers and
marks, so other Plugins (such as the registers and marks pickers) read and
change them without reaching into evil's runtime state.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from kelpye_core_plugins.evil.implementations.registers import Registers
from kelpye_core_plugins.evil.implementations.state import EvilState
from kelpye_core_plugins.evil.interfaces import Evil, Mark, RegisterValue
from kelpye.interfaces.text.buffer import BufferId

LOCAL_MARKS = frozenset("abcdefghijklmnopqrstuvwxyz<>[].^")


class EvilService(Evil):
    def __init__(self, ev: EvilState) -> None:
        self._ev = ev

    @property
    def _registers(self) -> Registers:
        return self._ev.registers

    def register(self, name: str) -> RegisterValue | None:
        return self._registers.register(name)

    def set_register(self, name: str, value: RegisterValue) -> None:
        self._registers.set_register(name, value)

    def registers(self) -> Mapping[str, RegisterValue]:
        return self._registers.registers()

    def clear_register(self, name: str) -> None:
        self._registers.clear_register(name)

    def marks(self, buffer: BufferId) -> Sequence[Mark]:
        own = sorted(self._ev.marks.get(buffer, {}).items())
        out = [Mark(name, buffer, spot.pos) for name, spot in own]
        buffers = self._ev.api.buffers
        for name, (b, spot) in sorted(self._ev.global_marks.items()):
            if buffers.get(b) is not None:
                out.append(Mark(name, b, spot.pos))
        return out

    def delete_mark(self, buffer: BufferId, name: str) -> None:
        if len(name) != 1 or not (name.isupper() or name in LOCAL_MARKS):
            raise ValueError(f"not a mark: {name!r}")
        if name.isupper():
            self._ev.global_marks.pop(name, None)
        else:
            self._ev.marks.get(buffer, {}).pop(name, None)
