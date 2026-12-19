"""``matches`` (lsp/interfaces/registrations.py): whether a registration's
document selector covers a file. Selectors come from the server, so
patterns are bounded."""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest
from lsprotocol import types as lsp

from kelpye.interfaces.hosts.location import HostId, Location
from kelpye_core_plugins.lsp.interfaces.registrations import MAX_ALTERNATIVES, MAX_PATTERN, matches

HOST = HostId("fake")
FILE = Location(HOST, PurePosixPath("/ws/src/main.go"))


def pattern(p: str | lsp.RelativePattern) -> list[lsp.DocumentFilter]:
    return [lsp.TextDocumentFilterPattern(pattern=p)]


def test_none_covers_everything() -> None:
    assert matches(None, FILE, "go")


def test_empty_selector_covers_nothing() -> None:
    assert not matches([], FILE, "go")


def test_language() -> None:
    assert matches([lsp.TextDocumentFilterLanguage(language="go")], FILE, "go")
    assert not matches([lsp.TextDocumentFilterLanguage(language="python")], FILE, "go")


def test_scheme_only_file() -> None:
    assert matches([lsp.TextDocumentFilterScheme(scheme="file")], FILE, "go")
    assert not matches([lsp.TextDocumentFilterScheme(scheme="untitled")], FILE, "go")


def test_fields_anded_filters_ored() -> None:
    go_file = lsp.TextDocumentFilterLanguage(language="go", scheme="file", pattern="**/*.go")
    assert matches([go_file], FILE, "go")
    assert not matches([lsp.TextDocumentFilterLanguage(language="go", pattern="**/*.py")], FILE, "go")
    assert not matches([lsp.TextDocumentFilterLanguage(language="go", scheme="untitled")], FILE, "go")
    assert matches([lsp.TextDocumentFilterLanguage(language="python"), go_file], FILE, "go")


@pytest.mark.parametrize(("glob", "expected"), [
    ("**/*.go", True),
    ("/ws/**", True),
    ("/ws/**/*.go", True),
    ("/ws/src/main.go", True),
    ("/ws/*.go", False),  # * stays within a segment
    ("/ws/*/main.go", True),
    ("/ws/src/m??n.go", True),
    ("/ws/src/m?n.go", False),
    ("**/*.{go,mod}", True),
    ("**/*.{py,rs}", False),
    ("/ws/src/[l-n]ain.go", True),
    ("/ws/src/[!m]ain.go", False),
    ("**/main.go", True),
    ("**", True),
    ("*.go", False),  # over the whole path
    ("/ws/src/main.g", False),
    ("/ws/src/main.go.bak", False),
    ("/ws/src/main(go", False),  # regex characters are literal
])
def test_glob(glob: str, expected: bool) -> None:
    assert matches(pattern(glob), FILE, "go") is expected


def test_literal_regex_characters() -> None:
    odd = Location(HOST, PurePosixPath("/ws/a+b (1).go"))
    assert matches(pattern("/ws/a+b (1).go"), odd, "go")
    assert not matches(pattern("/ws/aab (1).go"), odd, "go")


def test_relative_pattern_under_its_base() -> None:
    assert matches(pattern(lsp.RelativePattern(base_uri="file:///ws/src", pattern="*.go")), FILE, "go")
    folder = lsp.WorkspaceFolder(uri="file:///ws", name="ws")
    assert matches(pattern(lsp.RelativePattern(base_uri=folder, pattern="**/*.go")), FILE, "go")
    assert not matches(pattern(lsp.RelativePattern(base_uri="file:///ws", pattern="*.go")), FILE, "go")
    assert not matches(pattern(lsp.RelativePattern(base_uri="file:///other", pattern="**")), FILE, "go")
    assert not matches(pattern(lsp.RelativePattern(base_uri="https://x/ws", pattern="**")), FILE, "go")


def test_notebook_filters_never_match() -> None:
    assert not matches([lsp.NotebookCellTextDocumentFilter(notebook="jupyter", language="go")], FILE, "go")


@pytest.mark.security
def test_patterns_bounded() -> None:
    long = "/ws/" + "*" * MAX_PATTERN + "**"
    assert not matches(pattern(long), FILE, "go")
    many = "**/*.{" + ",".join(f"x{i}" for i in range(MAX_ALTERNATIVES)) + ",go}"
    assert not matches(pattern(many), FILE, "go")
    some = "**/*.{" + ",".join(f"x{i}" for i in range(MAX_ALTERNATIVES - 1)) + ",go}"
    assert matches(pattern(some), FILE, "go")


@pytest.mark.security
def test_pathological_pattern_is_fast() -> None:
    """Many stars against a long path that almost matches: no backtracking blow-up."""
    import time

    long = Location(HOST, PurePosixPath("/" + "a" * 1000 + "b"))
    deep = Location(HOST, PurePosixPath("/" + "a/" * 500 + "b"))
    started = time.monotonic()
    assert not matches(pattern("/" + "*a" * 50 + "c"), long, "go")
    assert not matches(pattern("/" + "**/a" * 50 + "c"), deep, "go")
    assert time.monotonic() - started < 1.0
