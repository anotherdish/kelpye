"""``ResolveLink`` (terminal/interfaces/links.py): what the token under a
terminal cell, or the OSC 8 hyperlink on it, links to.

Pure and total: every case is a table row, and every input from program
output either resolves to a well-formed target or to None.
"""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from kelpye.interfaces.hosts.location import LOCAL, Location, host_id
from kelpye_core_plugins.terminal.implementations.links import resolve_link
from kelpye_core_plugins.terminal.interfaces.links import (
    MAX_LINK_TOKEN,
    FileLink,
    LinkBase,
    LinkTarget,
    Osc8,
    UrlLink,
)

BASE = LinkBase(LOCAL, PurePosixPath("/w/proj"), PurePosixPath("/home/u"), frozenset({"myhost"}))


def loc(path: str) -> Location:
    return Location(LOCAL, PurePosixPath(path))


def text(path: str, line: int | None = None, col: int | None = None) -> FileLink:
    return FileLink(loc(path), line, col, "text", True)


def osc8(path: str, matches: bool) -> FileLink:
    return FileLink(loc(path), None, None, "osc8", matches)


def click(line: str, on: str, osc: Osc8 | None = None, base: LinkBase = BASE) -> LinkTarget | None:
    """Resolve with the first character of ``on``'s first occurrence clicked."""
    assert on in line, (on, line)
    return resolve_link(line, line.index(on), osc, base)


# --- the token under the click ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "on", "want"),
    [
        ("error in src/a.py here", "a.py", text("/w/proj/src/a.py")),
        ("error in src/a.py here", "src", text("/w/proj/src/a.py")),
        ("src/a.py", "py", text("/w/proj/src/a.py")),
        ('"src/a.py"', "src", text("/w/proj/src/a.py")),
        ("'src/a.py'", "a.py", text("/w/proj/src/a.py")),
        ("`src/a.py`", "a.py", text("/w/proj/src/a.py")),
        ("(src/a.py)", "a.py", text("/w/proj/src/a.py")),
        ("[src/a.py]", "a.py", text("/w/proj/src/a.py")),
        ("{src/a.py}", "a.py", text("/w/proj/src/a.py")),
        ("<src/a.py>", "a.py", text("/w/proj/src/a.py")),
        ("see src/a.py.", "a.py", text("/w/proj/src/a.py")),
        ("src/a.py, b.py", "a.py", text("/w/proj/src/a.py")),
        ("src/a.py; b.py", "a.py", text("/w/proj/src/a.py")),
        ("src/a.py: error", "a.py", text("/w/proj/src/a.py")),
        ("in (src/a.py),", "a.py", text("/w/proj/src/a.py")),
        ("f(1).txt", "f(1)", text("/w/proj/f(1).txt")),
    ],
)
def test_the_token_under_the_click_without_quotes_brackets_or_trailing_punctuation(
    line: str, on: str, want: LinkTarget
) -> None:
    assert click(line, on) == want


@pytest.mark.parametrize(
    ("line", "on", "want"),
    [
        ("src/a.py:12", "a.py", text("/w/proj/src/a.py", 12)),
        ("src/a.py:12:5", "a.py", text("/w/proj/src/a.py", 12, 5)),
        ("src/a.py:12:5: error: bad", "a.py", text("/w/proj/src/a.py", 12, 5)),
        ("src/a.py:12:", "a.py", text("/w/proj/src/a.py", 12)),
        ("(src/a.py:3),", "a.py", text("/w/proj/src/a.py", 3)),
        ("/etc/hosts:1", "hosts", text("/etc/hosts", 1)),
        ("a.py:x", "a.py", text("/w/proj/a.py:x")),
    ],
)
def test_a_line_and_column_suffix_is_split_off(line: str, on: str, want: LinkTarget) -> None:
    assert click(line, on) == want


@pytest.mark.parametrize(
    ("line", "on", "want"),
    [
        ('open "my file.txt" now', "file.txt", text("/w/proj/my file.txt")),
        ('open "my file.txt" now', "my", text("/w/proj/my file.txt")),
        ("open 'my file.txt' now", "file", text("/w/proj/my file.txt")),
        ('"my file.txt:4" x', "file", text("/w/proj/my file.txt", 4)),
        ('"a b" c.txt', "c.txt", text("/w/proj/c.txt")),
    ],
)
def test_a_path_with_spaces_counts_inside_quotes(line: str, on: str, want: LinkTarget) -> None:
    assert click(line, on) == want


def test_an_unquoted_path_with_spaces_is_only_the_word_clicked() -> None:
    assert click("open my file.txt now", "file") == text("/w/proj/file.txt")


def test_a_soft_wrapped_token_passed_joined_resolves_whole() -> None:
    # Two 20-column rows, "....../src/deep/dir/" and "file.py:7", joined by the caller.
    line = "see  /w/src/deep/dir/" + "file.py:7"
    assert click(line, "file.py") == text("/w/src/deep/dir/file.py", 7)
    assert click(line, "deep") == text("/w/src/deep/dir/file.py", 7)


@pytest.mark.parametrize(("line", "index"), [("a.py  b.py", 4), ("a.py", 4), ("a.py", -1), ("", 0), ("   ", 1)])
def test_whitespace_or_outside_the_line_is_none(line: str, index: int) -> None:
    assert resolve_link(line, index, None, BASE) is None


@pytest.mark.parametrize("line", ['""', "()", "'' x", "...", "(.)"])
def test_nothing_left_after_stripping_is_none(line: str) -> None:
    assert resolve_link(line, 0, None, BASE) is None


# --- paths --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("token", "want"),
    [
        ("a.txt", "/w/proj/a.txt"),
        ("./a.txt", "/w/proj/a.txt"),
        ("../x/a.txt", "/w/x/a.txt"),
        ("a/./b/../c", "/w/proj/a/c"),
        ("~", "/home/u"),
        ("~/x/y", "/home/u/x/y"),
        ("~/../v", "/home/v"),
        ("/etc/hosts", "/etc/hosts"),
        ("/a/../b", "/b"),
        ("/../../b", "/b"),
        ("../../../../b", "/b"),
        ("/a//b/", "/a/b"),
    ],
)
def test_relative_home_and_absolute_paths_resolve_normalised(token: str, want: str) -> None:
    assert click(f"x {token} y", token) == text(want)


def test_tilde_user_is_none() -> None:
    assert click("~other/x", "~") is None


def test_files_are_on_the_bases_host() -> None:
    base = LinkBase(host_id("t-remote"), PurePosixPath("/srv"), PurePosixPath("/root"))
    got = click("app.log", "app", base=base)
    assert got == FileLink(Location(host_id("t-remote"), PurePosixPath("/srv/app.log")), None, None, "text", True)


@pytest.mark.security
@pytest.mark.parametrize(
    "token",
    [
        "a\x00b.txt",
        "a\x01b.txt",
        "a\x7fb.txt",
        "bad�.txt",
        "bad\udcff.txt",
        "a" * (MAX_LINK_TOKEN + 1),
        "/" + "a" * MAX_LINK_TOKEN,
    ],
)
def test_control_characters_undecodable_text_and_over_long_tokens_are_none(token: str) -> None:
    assert resolve_link(token, 1, None, BASE) is None


def test_a_token_of_exactly_max_link_token_resolves() -> None:
    token = "/" + "a" * (MAX_LINK_TOKEN - 1)
    assert resolve_link(token, 1, None, BASE) == text(token)


# --- URLs ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "on", "want"),
    [
        ("see https://example.com/x.", "https", UrlLink("https://example.com/x")),
        ("(http://example.com/a?b=1#c)", "http", UrlLink("http://example.com/a?b=1#c")),
        ("<https://example.com/>", "example", UrlLink("https://example.com/")),
    ],
)
def test_plain_text_http_and_https_are_url_links(line: str, on: str, want: LinkTarget) -> None:
    assert click(line, on) == want


@pytest.mark.parametrize("token", ["ftp://example.com/x", "ssh://host/x", "javascript://x", "data://x"])
def test_plain_text_with_another_scheme_is_none(token: str) -> None:
    assert click(token, token[:3]) is None


def test_plain_text_file_url_is_read_as_a_file_link() -> None:
    assert click("file:///etc/hosts", "file") == text("/etc/hosts")
    assert click("file://otherhost/etc/hosts", "file") is None


# --- OSC 8 --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("target", "want"),
    [
        ("https://example.com/", UrlLink("https://example.com/")),
        ("http://example.com/a", UrlLink("http://example.com/a")),
        ("ftp://example.com/a", None),
        ("javascript:alert(1)", None),
        ("mailto:a@example.com", None),
        ("https://example.com/" + "a" * MAX_LINK_TOKEN, None),
    ],
)
def test_osc8_urls(target: str, want: LinkTarget | None) -> None:
    assert click("t-link", "t-link", Osc8(target, "t-link")) == want


def test_with_osc8_the_text_under_the_cell_isnt_read() -> None:
    got = click("src/a.py", "src", Osc8("https://example.com/", "src/a.py"))
    assert got == UrlLink("https://example.com/")


@pytest.mark.parametrize(
    ("target", "path"),
    [
        ("file:///w/proj/a.py", "/w/proj/a.py"),
        ("file://localhost/w/a.py", "/w/a.py"),
        ("file://LocalHost/w/a.py", "/w/a.py"),
        ("file://myhost/w/a.py", "/w/a.py"),
        ("file://MYHOST/w/a.py", "/w/a.py"),
        ("file:///w/my%20file.txt", "/w/my file.txt"),
        ("file:///w/%C3%A9.txt", "/w/é.txt"),
    ],
)
def test_osc8_file_urls_on_this_host(target: str, path: str) -> None:
    got = click("x", "x", Osc8(target, "x"))
    assert isinstance(got, FileLink)
    assert (got.location, got.line, got.col, got.source) == (loc(path), None, None, "osc8")


@pytest.mark.security
@pytest.mark.parametrize(
    "target",
    [
        "file://otherhost/w/a.py",
        "file://user@localhost/w/a.py",
        "file://localhost:22/w/a.py",
        "file:///w/%2e%2e/etc/passwd",
        "file:///w/%2E%2E/etc/passwd",
        "file:///w/../etc/passwd",
        "file:///w/./a.py",
        "file:///w/a%00b",
        "file:///w/a%0ab",
        "file:///w/a?x=1",
        "file:///w/a#L3",
        "file:///w/a%ZZ",
        "file:///w/%ff",
        "file:/w/a.py",
        "file:w/a.py",
    ],
)
def test_osc8_file_urls_naming_another_host_or_malformed_are_none(target: str) -> None:
    assert click("x", "x", Osc8(target, "x")) is None


@pytest.mark.parametrize(
    ("target", "shown", "matches"),
    [
        ("file:///w/proj/README.md", "README.md", True),
        ("file:///w/proj/README.md", "proj/README.md", True),
        ("file:///w/proj/README.md", "/w/proj/README.md", True),
        ("file:///w/proj/README.md", " README.md ", True),
        ("file:///w/proj/README.md", "(README.md),", True),
        ("file:///w/proj/README.md", "README.md:3", True),
        ("file:///w/my%20file.txt", "my file.txt", True),
        ("file:///w/proj/README.md", "ME.md", False),
        ("file:///w/proj/README.md", "oj/README.md", False),
        ("file:///w/proj/README.md", "other/README.md", False),
        ("file:///w/proj/README.md", "click here", False),
        ("file:///w/proj/README.md", "", False),
        ("file:///w/proj/README.md", "~/README.md", False),
        ("file:///etc/passwd", "README.md", False),
    ],
)
def test_text_matches_when_the_osc8_text_is_a_path_component_suffix_of_the_target(
    target: str, shown: str, matches: bool
) -> None:
    got = resolve_link("x", 0, Osc8(target, shown), BASE)
    assert isinstance(got, FileLink), got
    assert got.text_matches is matches
