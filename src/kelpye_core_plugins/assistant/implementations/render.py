"""How an assistant Buffer draws one session entry: its transcript text and
what the Plugin decorates it with. Pure functions of the entry, so a rebuilt
Buffer draws exactly what the old one did.

Agent text goes into the transcript as it came (it is untrusted, but only as
text); who wrote an entry is drawn as a header (Virtual Text) and, on every
line the agent wrote, a gutter mark, which no text can produce.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass

from kelpye.interfaces.runtime.agent_sessions import (
    AgentMessage,
    Diff,
    Entry,
    Notice,
    NoticeLevel,
    PermissionAsk,
    Plan,
    Thought,
    AgentSessionInfo,
    SessionState,
    ToolCall,
    UserMessage,
    clean_title,
)
from kelpye.interfaces.runtime.content import Mention, TextPart
from kelpye.interfaces.ui.style import Face, StyledRun
from kelpye_core_plugins.assistant.interfaces import AGENT, FOLDED, MENTION, TOOL, WAITING, YOU
from kelpye_core_plugins.assistant.interfaces.commands import assistant_branches_show

GUTTER = "▎"
MAX_DIFF_LINES = 400


@dataclass(frozen=True, slots=True)
class Link:
    """A file an entry points at: ``path`` as the agent gave it (untrusted), ``line`` 1-based."""

    path: str
    line: int | None


@dataclass(frozen=True, slots=True)
class Block:
    """One entry's lines (``text`` ends with a newline). Lines are relative
    to the block: ``header`` is drawn at the start of line 0, ``agent``
    lines get a gutter mark, ``spans`` are ``(line, start, end, face)``,
    ``mentions`` ``(line, start, end, mention)``."""

    text: str
    header: tuple[StyledRun, ...] = ()
    agent: tuple[int, ...] = ()
    spans: tuple[tuple[int, int, int, Face], ...] = ()
    links: tuple[tuple[int, Link], ...] = ()
    foldable: bool = False
    mentions: tuple[tuple[int, int, int, Mention], ...] = ()

    @property
    def lines(self) -> int:
        return self.text.count("\n")


class _Lines:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.agent: list[int] = []
        self.spans: list[tuple[int, int, int, Face]] = []
        self.links: list[tuple[int, Link]] = []
        self.mentions: list[tuple[int, int, int, Mention]] = []

    def add(self, text: str, face: Face | None = None, *, agent: bool = True) -> int:
        for line in text.split("\n"):
            n = len(self.lines)
            self.lines.append(line)
            if agent:
                self.agent.append(n)
            if face is not None and line:
                self.spans.append((n, 0, len(line), face))
        return len(self.lines) - 1

    def block(self, header: tuple[StyledRun, ...], *, foldable: bool = False) -> Block:
        return Block("".join(line + "\n" for line in self.lines), header, tuple(self.agent), tuple(self.spans),
                     tuple(self.links), foldable, tuple(self.mentions))


def you() -> tuple[StyledRun, ...]:
    return StyledRun(" You ", (YOU,)), StyledRun(" ")


def agent_header(label: str) -> tuple[StyledRun, ...]:
    return StyledRun(f" {label} ", (AGENT,)), StyledRun(" ")


def location(link: Link) -> str:
    """``path:line:1``, or the path alone without a line."""
    path = clean_title(link.path, 1000)
    return f"{path}:{link.line}:1" if link.line is not None else path


def _diff(out: _Lines, d: Diff) -> None:
    out.add(f"  diff {clean_title(d.path, 1000)}", TOOL)
    old = (d.old or "").splitlines()
    new = d.new.splitlines()
    for i, line in enumerate(difflib.unified_diff(old, new, lineterm="", n=1)):
        if i < 2:  # the ---/+++ header
            continue
        if i >= MAX_DIFF_LINES:
            out.add("  …")
            break
        face = "diff-plus" if line.startswith("+") else "diff-minus" if line.startswith("-") else None
        out.add("  " + line, face)


def entry(e: Entry, label: str, *, folded: bool) -> Block:
    """``e`` drawn for an agent labelled ``label``; ``folded`` hides what a
    thought, tool call or context line holds beyond its first line."""
    out = _Lines()
    match e.body:
        case UserMessage(text, context, titles, mentions):
            out.add(text, agent=False)
            for m in mentions:
                before = text[:m.start]
                line, col = before.count("\n"), m.start - (before.rfind("\n") + 1)
                out.mentions.append((line, col, col + m.end - m.start, m))
                out.spans.append((line, col, col + m.end - m.start, MENTION))
            if context is not None:
                out.add(f"context: {len(titles)} items ({context})", FOLDED, agent=False)
                if not folded:
                    for title in titles:
                        out.add(f"  {title}", FOLDED, agent=False)
            return out.block(you(), foldable=context is not None)
        case AgentMessage(text):
            out.add(text.rstrip("\n"))
        case Thought(text):
            if folded:
                first, _, rest = text.strip().partition("\n")
                out.add(f"thought: {clean_title(first, 80)}{' …' if rest.strip() else ''}", FOLDED)
            else:
                out.add("thought:", FOLDED)
                out.add(text, FOLDED)
            return out.block(agent_header(label), foldable=True)
        case ToolCall(_, tool, title, status, locations, content):
            mark = "▸" if folded else "▾"
            out.add(f"{mark} {tool.value} {title} — {status.value}", TOOL)
            for loc in locations:
                link = Link(loc.path, loc.line)
                out.links.append((out.add(f"  {location(link)}", TOOL), link))
            if not folded:
                for c in content:
                    if isinstance(c, Diff):
                        _diff(out, c)
                    elif isinstance(c, TextPart):
                        out.add("\n".join("  " + line for line in c.text.split("\n")))
            return out.block(agent_header(label), foldable=bool(content))
        case Plan(items):
            out.add("plan:")
            for item in items:
                out.add(f"  [{'x' if item.done else ' '}] {clean_title(item.text)}")
        case PermissionAsk(_, permission, title, outcome):
            if outcome is None:
                out.add(f"? {permission} {title} — waiting for you", WAITING)
            else:
                out.add(f"? {permission} {title} — {outcome.value}", TOOL)
        case Notice(level, text):
            face = {NoticeLevel.ERROR: "error", NoticeLevel.WARNING: "warning"}.get(level, "info")
            out.add(text, face, agent=False)
            return out.block((StyledRun(f" {level.value} ", (face,)), StyledRun(" ")))
    return out.block(agent_header(label))


def status(info: AgentSessionInfo, *, went_back: bool = False) -> Block:
    """What stands after the entries: that the conversation ``went_back``, so
    more follows on another branch, the messages queued, or how to resume a session that isn't live."""
    state, queue = info.state, info.need_conversation().queue
    if queue or went_back and state is SessionState.IDLE:
        out = _Lines()
        if went_back:
            out.add(f"you went back: your next message starts a branch — {assistant_branches_show.name} shows the others",
                    FOLDED, agent=False)
        for q in queue:
            out.add(f"queued: {clean_title(q.text, 100)}", FOLDED, agent=False)
        if queue and state is SessionState.IDLE:
            out.add("held — RET with nothing typed sends the next", FOLDED, agent=False)
        return out.block(())
    if state is SessionState.ENDED:
        return Block("ended — RET to resume, or send a message\n", spans=((0, 0, 5, FOLDED),), foldable=True)
    if state is SessionState.FAILED:
        return Block("failed — RET to try again\n", spans=((0, 0, 6, "error"),), foldable=True)
    return Block("")


__all__ = ["GUTTER", "Block", "Link", "agent_header", "entry", "location", "status", "you"]
