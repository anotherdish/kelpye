"""The plain-text output of one command, for ``agent-terminal-run``.

It reads the same bytes the engine does, but as a stream rather than a
grid, so a long line isn't broken where the screen wrapped it and nothing
depends on how much scrollback is kept. Text between the shell's OSC 133 C
(output starts) and D (it finished) is kept, escape sequences dropped, a
carriage return starting the line again (progress bars keep their last
state) and backspace erasing. Only the last ``limit`` characters are kept;
``cut`` counts the rest.
"""

from __future__ import annotations

from collections import deque

_GROUND, _ESC, _CSI, _STRING, _STRING_ESC = range(5)
_MAX_OSC = 64  # bytes of an OSC kept to recognise 133;C and 133;D


class Capture:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.started = False  # OSC 133 C seen
        self.finished = False  # OSC 133 D seen after it
        self.cut = 0
        self._lines: deque[str] = deque()
        self._kept = 0  # characters in _lines, a newline each included
        self._line = bytearray()
        self._cr = False
        self._state = _GROUND
        self._osc: bytearray | None = None  # the OSC being read; None in DCS/APC/PM/SOS

    def feed(self, data: bytes) -> None:
        if self.finished:
            return
        for b in data:
            state = self._state
            if state == _GROUND:
                if b == 0x1B:
                    self._state = _ESC
                elif self.started:
                    self._char(b)
            elif state == _ESC:
                if b == 0x5B:  # [
                    self._state = _CSI
                elif b == 0x5D:  # ]
                    self._state, self._osc = _STRING, bytearray()
                elif b in (0x50, 0x58, 0x5E, 0x5F):  # P X ^ _
                    self._state, self._osc = _STRING, None
                elif 0x20 <= b <= 0x2F:
                    pass  # intermediates; the final comes next
                else:
                    self._state = _GROUND
            elif state == _CSI:
                if 0x40 <= b <= 0x7E:
                    self._state = _GROUND
            elif state == _STRING:
                if b == 0x07 and self._osc is not None:
                    self._end_string()
                elif b == 0x1B:
                    self._state = _STRING_ESC
                elif b in (0x18, 0x1A):
                    self._state = _GROUND
                elif self._osc is not None and len(self._osc) < _MAX_OSC:
                    self._osc.append(b)
            else:  # _STRING_ESC
                if b == 0x5C:  # ST
                    self._end_string()
                else:
                    self._state = _GROUND
                    if b == 0x5B:
                        self._state = _CSI
            if self.finished:
                return

    def _end_string(self) -> None:
        self._state = _GROUND
        osc = bytes(self._osc) if self._osc is not None else b""
        if osc.startswith(b"133;C"):
            self.started = True
        elif osc.startswith(b"133;D") and self.started:
            self.finished = True

    def _char(self, b: int) -> None:
        if b == 0x0A:
            self._newline()
        elif b == 0x0D:
            self._cr = True
            return
        elif b == 0x08:
            if self._line:
                del self._line[-1]
                while self._line and 0x80 <= self._line[-1] < 0xC0:  # the rest of a UTF-8 character
                    del self._line[-1]
        elif b == 0x09 or b >= 0x20 and b != 0x7F:
            if self._cr:
                self._line.clear()
            self._line.append(b)
            if len(self._line) > 4 * self.limit + 4:
                half = len(self._line) // 2
                self.cut += len(bytes(self._line[:half]).decode("utf-8", "replace"))
                del self._line[:half]
        self._cr = False

    def _newline(self) -> None:
        line = bytes(self._line).decode("utf-8", "replace")
        self._line.clear()
        self._lines.append(line)
        self._kept += len(line) + 1
        while self._lines and self._kept - len(self._lines[0]) - 1 >= self.limit:
            first = self._lines.popleft()
            self._kept -= len(first) + 1
            self.cut += len(first) + 1

    def text(self) -> tuple[str, int]:
        """The output kept and how many characters were cut from its front."""
        last = bytes(self._line).decode("utf-8", "replace")
        if not last.strip():
            last = ""  # what a shell draws before its prompt (zsh's PROMPT_SP), not output
        text = "\n".join([*self._lines, last])
        extra = max(0, len(text) - self.limit)
        return text[extra:], self.cut + extra
