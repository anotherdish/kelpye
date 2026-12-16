"""Text safety and cell widths (implementations/textsafe.py, ui/client.py)."""

from __future__ import annotations

import unicodedata

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.implementations.textsafe import joins_emoji, render_char, safe_output, sanitize, units
from kelpye.interfaces.ui.cells import cell_width
from kelpye.interfaces.ui.client import (
    AssetChunk,
    AssetRef,
    BrowserCommand,
    Clipboard,
    EmbedOpen,
    EmbedPost,
    Exit,
    Font,
    Frame,
    Line,
    OpenPage,
    Rect,
    ResolvedStyle,
    Run,
    ViewFrame,
)
from kelpye.interfaces.ui.embed import BrowserAction, EmbedId
from kelpye.interfaces.ui.view import ViewId


@pytest.mark.parametrize(
    ("ch", "shown"),
    [
        ("\x1b", "^["),
        ("\x00", "^@"),
        ("\t", "^I"),
        ("\x7f", "^?"),
        ("\x9b", "^[["),  # C1 CSI in its 7-bit form
        ("\ud800", "�"),  # a lone surrogate
        ("‮", "<U+202E>"),  # right-to-left override
        ("⁦", "<U+2066>"),  # left-to-right isolate
        ("​", "<U+200B>"),  # zero-width space
        ("﻿", "<U+FEFF>"),
        ("\U000e0041", "<U+E0041>"),  # an invisible tag character
        (" ", "<U+2028>"),  # line separator
    ],
)
def test_unsafe_characters_are_shown_visibly(ch: str, shown: str) -> None:
    assert render_char(ch) == (shown, True)


@pytest.mark.parametrize("ch", ["a", " ", "~", "é", "中", "😀", "́"])
def test_ordinary_characters_are_unchanged(ch: str) -> None:
    assert render_char(ch) == (ch, False)


def test_cell_widths() -> None:
    assert cell_width("abc") == 3
    assert cell_width("中文") == 4
    assert cell_width("é") == 1  # a combining mark takes no cell
    assert cell_width("ｱ") == 1  # halfwidth katakana


@given(st.text())
def test_sanitize_is_idempotent_and_leaves_nothing_invisible(s: str) -> None:
    once = sanitize(s)
    assert sanitize(once) == once
    assert not any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") for c in once)


def _frame(text: str) -> Frame:
    vf = ViewFrame(ViewId("v1"), Rect(0, 0, 10, 2), 0, (Line(0, 0, (Run(text, 0),), (Run(text, 0),)),),
                   Rect(0, 0, 10, 1), mode_line=(Run(text, 0),))
    return Frame(1, 0, (ResolvedStyle("#000000", "#ffffff"),), (vf,), vf, ViewId("v1"), Font(text, 11.0))


def test_safe_output_reaches_every_string_of_a_frame() -> None:
    out = safe_output(_frame("a\x1b[2Jb"))
    assert isinstance(out, Frame)
    for vf in (*out.views, out.echo):
        assert vf.lines[0].runs[0].text == "a^[[2Jb"
        assert vf.lines[0].gutter[0].text == "a^[[2Jb"
        assert vf.mode_line is not None and vf.mode_line[0].text == "a^[[2Jb"
    assert out.font.family == "a^[[2Jb"


def test_safe_output_returns_safe_messages_unchanged() -> None:
    frame = _frame("plain")
    assert safe_output(frame) is frame


def test_safe_output_covers_other_messages() -> None:
    opened = EmbedOpen(EmbedId("e1"), 1, "alt‮", OpenPage("in\x07dex", (AssetRef("in\x07dex", "0" * 64, 1, "text/html"),)),
                       label="Agent​")
    out = safe_output(opened)
    assert isinstance(out, EmbedOpen)
    assert (out.alt, out.label) == ("alt<U+202E>", "Agent<U+200B>")
    assert isinstance(out.content, OpenPage)
    assert out.content.entry == out.content.assets[0].path == "in^Gdex"
    assert safe_output(Exit("bye\x1b")) == Exit("bye^[")
    cmd = safe_output(BrowserCommand(EmbedId("e1"), ViewId("v1"), BrowserAction.NAVIGATE, "https://x/‮"))
    assert isinstance(cmd, BrowserCommand) and cmd.url == "https://x/<U+202E>"


def test_documented_exceptions_are_delivered_unchanged() -> None:
    clip = Clipboard("a\x1bb‮")
    post = EmbedPost(EmbedId("e1"), ViewId("v1"), '"‮"')
    chunk = AssetChunk("0" * 64, b"\x1b\x00")
    assert safe_output(clip) is clip
    assert safe_output(post) is post
    assert safe_output(chunk) is chunk


def test_exceptions_still_lose_lone_surrogates() -> None:
    # They can't be encoded as UTF-8, so the wire couldn't carry them.
    assert safe_output(Clipboard("a\ud800\x1b")) == Clipboard("a\ufffd\x1b")
    post = safe_output(EmbedPost(EmbedId("e1"), ViewId("v1"), '"\udfff"'))
    assert isinstance(post, EmbedPost) and post.json == '"\ufffd"'
