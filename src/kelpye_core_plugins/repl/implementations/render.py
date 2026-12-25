"""How the Python Console draws one Evaluation: its transcript text and the rich
outputs to embed below its lines. Pure functions of the Evaluation, so a
rebuilt Console draws exactly what the old one did.
"""

from __future__ import annotations

from dataclasses import dataclass

from kelpye.interfaces.runtime.python import Evaluation, Failure, MimeBundle, Result, Stream
from kelpye.interfaces.ui.embed import IMAGE_TYPES, Asset, Image, Page

IMAGE_ORDER = tuple(t for t in ("image/png", "image/jpeg", "image/webp") if t in IMAGE_TYPES)


@dataclass(frozen=True, slots=True)
class Rich:
    """A rich output drawn as an Embed below ``line`` of its block."""

    line: int
    output: int  # index into Evaluation.outputs
    content: Image | Page


@dataclass(frozen=True, slots=True)
class Block:
    """One Evaluation's transcript text, ending in a blank line."""

    text: str
    rich: tuple[Rich, ...] = ()


def plain(bundle: MimeBundle) -> str:
    text = bundle.get("text/plain", "")
    return text if isinstance(text, str) else ""


def image(bundle: MimeBundle) -> tuple[str, bytes] | None:
    """The first image of ``IMAGE_TYPES`` in ``bundle``."""
    for media_type in IMAGE_ORDER:
        data = bundle.get(media_type)
        if isinstance(data, bytes):
            return media_type, data
    return None


def rich_content(bundle: MimeBundle) -> Image | Page | None:
    """An image as an Image; else ``text/html`` as a Page whose scripts run
    with no handler, so they can't reach the Shell. ``text/plain`` is the
    alt text of both.
    """
    alt = plain(bundle)
    found = image(bundle)
    if found is not None:
        return Image(found[1], found[0], alt)
    html = bundle.get("text/html")
    if isinstance(html, str):
        return Page({"index.html": Asset(html.encode(), "text/html")}, alt=alt, scripts=True)
    return None


def header(ev: Evaluation) -> str:
    who = f" {ev.label}" if ev.label else ""
    queued = " (queued)" if ev.status == "queued" else ""
    return f"In [{ev.number}]{who}{queued}: "


def prompt(number: int) -> str:
    """The input region's prompt: the number its code will run as."""
    return f"In [{number}]: "


def continuation(head: str) -> str:
    """The prefix of a code line after the first, aligned under ``head``."""
    return "...: ".rjust(len(head))


def block(ev: Evaluation) -> Block:
    head = header(ev)
    code = ev.code.rstrip("\n").split("\n")
    more = continuation(head)
    lines = [head + code[0], *(more + line for line in code[1:])]
    rich: list[Rich] = []
    stream = ""  # Stream text not yet ended by a newline

    def flush() -> None:
        nonlocal stream
        if stream:
            lines.extend(stream.removesuffix("\n").split("\n"))
            stream = ""

    for i, out in enumerate(ev.outputs):
        if isinstance(out, Stream):
            stream += out.text
            continue
        flush()
        if isinstance(out, Failure):
            tb = "\n".join(out.traceback).rstrip("\n")
            lines.extend((tb or f"{out.ename}: {out.evalue}").split("\n"))
            continue
        text = plain(out.bundle)
        if isinstance(out, Result):
            text = f"Out[{ev.number}]: {text}"
        lines.extend(text.split("\n"))
        try:
            content = rich_content(out.bundle)
        except ValueError:  # an asset over the size limit: drawn as text
            content = None
        if content is not None:
            rich.append(Rich(len(lines) - 1, i, content))
    flush()
    if ev.status in ("cancelled", "interrupted"):
        lines.append(f"[{ev.status}]")
    return Block("\n".join(lines) + "\n\n", tuple(rich))


def note(text: str) -> Block:
    return Block(f"-- {text}\n\n")


__all__ = ["Block", "Rich", "block", "continuation", "image", "note", "plain", "prompt", "rich_content"]
