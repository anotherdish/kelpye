"""scripts/vendor_highlight_queries.py: renaming legacy captures, the
predicate rule, Lua pattern translation and reading the archive safely.
Nothing here touches the network."""

from __future__ import annotations

import io
import re
import tarfile

import pytest

from kelpye_core_plugins.syntax.interfaces.highlight import CAPTURE_ROOTS
from scripts.vendor_highlight_queries import (
    RENAMES,
    SUPPORTED,
    VendorError,
    captures,
    legacy_prefix,
    lua_to_regex,
    normalise,
    read_members,
    rename,
)


def test_every_rename_lands_on_a_current_name() -> None:
    for old, new in RENAMES.items():
        assert legacy_prefix(new) is None, (old, new)
        assert new.split(".")[0] in CAPTURE_ROOTS, (old, new)
        assert old.split(".")[0] not in CAPTURE_ROOTS or "." in old, old


@pytest.mark.parametrize(("old", "new"), [
    ("conditional", "keyword.conditional"), ("repeat", "keyword.repeat"), ("include", "keyword.import"),
    ("field", "property"), ("method", "function.method"), ("method.call", "function.method.call"),
    ("parameter", "variable.parameter"), ("namespace", "module"), ("float", "number.float"),
    ("storageclass", "keyword.modifier"), ("exception", "keyword.exception"), ("symbol", "string.special.symbol"),
    ("string.regex", "string.regexp"), ("text.title.1", "markup.heading.1"), ("text.strong", "markup.strong"),
    ("text.uri", "markup.link.url"), ("escape", "string.escape"),
    # current names are left alone, including ones that share a legacy name's first segment
    ("keyword", "keyword"), ("string.regexp", "string.regexp"), ("textual", "textual"), ("_x", "_x"),
])
def test_rename(old: str, new: str) -> None:
    assert rename(old) == new


def test_renames_reach_predicates_and_keep_everything_else() -> None:
    text = '; @field in a comment\n((identifier) @field (#eq? @field "@field"))\n"if" @conditional\n'
    got = normalise(text)
    assert got.text == '; @field in a comment\n((identifier) @property (#eq? @property "@field"))\n' \
        '"if" @keyword.conditional\n'
    assert got.renamed == {"field": "property", "conditional": "keyword.conditional"}
    assert (got.translated, got.dropped) == ([], [])


def test_patterns_with_predicates_kelpye_doesnt_apply_are_dropped_whole() -> None:
    text = (
        '(identifier) @variable\n'
        '((identifier) @constant\n  (#vim-match? @constant "^\\\\u"))\n'
        '((call) @x (#has-ancestor? @x block) (#set! priority 105)) @y\n'
        '((string) @string (#match? @string "^r") (#set! "priority" 90))\n'
    )
    got = normalise(text)
    assert got.text.splitlines() == [
        "(identifier) @variable",
        "; kelpye: dropped a pattern using #vim-match?, which kelpye doesn't apply",
        "; kelpye: dropped a pattern using #has-ancestor?, which kelpye doesn't apply",
        '((string) @string (#match? @string "^r") (#set! "priority" 90))',
    ]
    assert got.dropped == [{"line": 2, "predicates": ["vim-match?"]}, {"line": 4, "predicates": ["has-ancestor?"]}]
    assert normalise(got.text).text == got.text  # idempotent


def test_lua_match_becomes_match_only_when_provably_the_same() -> None:
    got = normalise('((identifier) @constant (#lua-match? @constant "^%u[%u%d_]*$"))\n'
                    '((identifier) @x (#not-lua-match? @x "^_"))\n'
                    '((identifier) @y (#lua-match? @y "^.+$"))\n')
    assert got.text.splitlines() == [
        '((identifier) @constant (#match? @constant "^[A-Z][A-Z0-9_]*$"))',
        '((identifier) @x (#not-match? @x "^_"))',
        "; kelpye: dropped a pattern using #lua-match?, which kelpye doesn't apply",
    ]
    assert [t["line"] for t in got.translated] == [1, 2]


@pytest.mark.parametrize(("lua", "regex"), [
    ("^%u", "^[A-Z]"), ("^_*[%u_][%u%d_]*$", "^_*[A-Z_][A-Z0-9_]*$"), ("%.", "\\."), ("a-b", "a*?b"),
    ("^[a-f]+$", "^[a-f]+$"), ("%s", "[\\t\\n\\x0B\\x0C\\r ]"), ("^%%$", "^\\%$"),
])
def test_lua_to_regex_translates(lua: str, regex: str) -> None:
    assert lua_to_regex(lua) == regex


@pytest.mark.parametrize("lua", [
    ".", "^.*$", "%A", "[^a]", "%bxy", "%f[%w]", "(a)", "%1", "a^", "a$b", "é", "[a", "%", "%z",
])
def test_lua_to_regex_refuses_what_it_cant_show_equal(lua: str) -> None:
    assert lua_to_regex(lua) is None


@pytest.mark.parametrize("lua", ["^%u[%u%d_]*$", "^_*[%u_][%u%d_]*$", "^%l+%-%d?$", "^[a-f%d]+$", "x-y"])
def test_translated_patterns_agree_with_lua_on_samples(lua: str) -> None:
    """Checked against Lua's semantics by hand-written expectations."""
    regex = re.compile(lua_to_regex(lua) or "(?!)")
    samples = {"ABC_1": None, "Abc": None, "_A1": None, "abc-1": None, "ff09": None, "xxy": None, "É": None,
               "": None, "x": None}
    lua_matches = {
        "^%u[%u%d_]*$": {"ABC_1"},
        "^_*[%u_][%u%d_]*$": {"ABC_1", "_A1"},
        "^%l+%-%d?$": {"abc-1"},
        "^[a-f%d]+$": {"ff09"},
        "x-y": {"xxy"},
    }[lua]
    assert {s for s in samples if regex.search(s)} == lua_matches


def test_normalise_refuses_text_it_cant_read() -> None:
    for bad in ("((identifier) @x", ")", "@x", "(a) @x \x00"):
        with pytest.raises(VendorError):
            normalise(bad)


def test_supported_predicates_are_the_engines() -> None:
    assert {"eq?", "match?", "any-of?", "set!"} <= SUPPORTED
    assert not {"lua-match?", "vim-match?", "is?", "is-not?", "offset!", "has-ancestor?", "contains?"} & SUPPORTED


def test_captures_ignores_strings_and_comments() -> None:
    assert captures('; @a\n((b) @c (#eq? @c "@d"))') == {"c"}


# --- the archive --------------------------------------------------------------------------------


def tar_of(*members: tuple[str, bytes | None, bytes]) -> io.BytesIO:
    """(name, data, type) members; data None for a link."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            info.type = kind
            if data is not None:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            else:
                info.linkname = "/etc/passwd"
                tar.addfile(info)
    buf.seek(0)
    return buf


@pytest.mark.security
def test_read_members_takes_only_wanted_regular_files_into_memory() -> None:
    stream = tar_of(("../../evil", b"x", tarfile.REGTYPE), ("parsers/a/q.scm", b"(a) @b", tarfile.REGTYPE))
    assert read_members(stream, {"parsers/a/q.scm", "missing"}) == {"parsers/a/q.scm": b"(a) @b"}


@pytest.mark.security
@pytest.mark.parametrize("members", [
    [("q", None, tarfile.SYMTYPE)],
    [("q", None, tarfile.LNKTYPE)],
    [("q", b"a", tarfile.REGTYPE), ("q", b"b", tarfile.REGTYPE)],
    [("q", b"x" * 11, tarfile.REGTYPE)],
])
def test_read_members_refuses_links_duplicates_and_oversized_members(
    members: list[tuple[str, bytes | None, bytes]]
) -> None:
    with pytest.raises(VendorError):
        read_members(tar_of(*members), {"q"}, max_bytes={"q": 10})
