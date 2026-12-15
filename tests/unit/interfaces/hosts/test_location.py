"""HostIds and Locations (kelpye.interfaces.hosts.location)."""

from pathlib import PurePosixPath as PP

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.interfaces.hosts.location import LOCAL, HostId, Location, host_id

security = pytest.mark.security


def L(path: str, host: str = "local") -> Location:
    return Location(HostId(host), PP(path))


# --- host_id -------------------------------------------------------------------


@pytest.mark.parametrize("value", ["local", "a", "h-1.x_y", "A9"])
def test_host_id_accepts_valid(value: str) -> None:
    assert host_id(value) == value


@security
def test_host_id_rejects_leading_dash() -> None:
    with pytest.raises(ValueError):
        host_id("-oProxyCommand=x")


@security
@pytest.mark.parametrize("value", ["", "a:b", "a/b", "a b", "a\n", "a\t", "é", ".a", "_a"])
def test_host_id_rejects_colon_slash_whitespace_newline_empty_nonascii(value: str) -> None:
    with pytest.raises(ValueError):
        host_id(value)


# --- construction --------------------------------------------------------------


@security
@pytest.mark.parametrize("host", ["-x", "a:b", ""])
def test_location_rejects_bad_host(host: str) -> None:
    with pytest.raises(ValueError):
        L("/a", host)


def test_location_rejects_relative() -> None:
    with pytest.raises(ValueError):
        L("a/b")


@security
@pytest.mark.parametrize("path", ["/a/../b", "/.."])
def test_location_rejects_dot_and_dotdot(path: str) -> None:
    with pytest.raises(ValueError):
        L(path)


def test_location_rejects_leading_double_slash() -> None:
    with pytest.raises(ValueError):
        L("//a")


@security
def test_location_rejects_nul() -> None:
    with pytest.raises(ValueError):
        L("/a\0b")


def test_location_rejects_str_path() -> None:
    with pytest.raises(ValueError):
        Location(LOCAL, "/a")  # type: ignore[arg-type]


def test_location_root_is_valid() -> None:
    L("/")


# --- parse ---------------------------------------------------------------------


def test_parse_local_path() -> None:
    assert Location.parse("/a/b") == L("/a/b")


def test_parse_file_uri() -> None:
    assert Location.parse("file:///a/b") == L("/a/b")


def test_parse_file_uri_localhost_authority() -> None:
    assert Location.parse("file://localhost/a") == L("/a")


@security
def test_parse_file_uri_other_authority_rejected() -> None:
    with pytest.raises(ValueError):
        Location.parse("file://box/a")


def test_parse_scp_form_is_literal() -> None:
    assert Location.parse("h:/a%20b") == L("/a%20b", "h")


def test_parse_ssh_uri() -> None:
    assert Location.parse("ssh://h/a/b") == L("/a/b", "h")


def test_parse_percent_decodes_path() -> None:
    assert Location.parse("file:///a%20b/%C3%BC") == L("/a b/ü")
    assert Location.parse("ssh://h/%25") == L("/%", "h")


@security
@pytest.mark.parametrize("text", ["/a/./b", "/a/../b", "ssh://h/a/./b", "file:///a/../b"])
def test_parse_rejects_dot_segments(text: str) -> None:
    # PurePosixPath drops "." before Location sees it, so typed text is where
    # a "." segment is caught.
    with pytest.raises(ValueError):
        Location.parse(text)


def test_parse_trailing_slash_dropped() -> None:
    assert Location.parse("/a/b/") == L("/a/b")
    assert Location.parse("ssh://h/a/") == L("/a", "h")


@pytest.mark.parametrize("text", ["~", "~/x", "h:~/x"])
def test_parse_rejects_tilde_forms(text: str) -> None:
    with pytest.raises(ValueError):
        Location.parse(text)


def test_parse_literal_tilde_component_ok() -> None:
    assert Location.parse("/~x") == L("/~x")


@pytest.mark.parametrize("text", ["", "a/b", "file://", "ssh://h"])
def test_parse_rejects_relative_and_empty(text: str) -> None:
    with pytest.raises(ValueError):
        Location.parse(text)


@security
@pytest.mark.parametrize(
    "text", ["file:///a?x=1", "file:///a#f", "ssh://u@h/a", "ssh://h:22/a", "ssh://h/a?q"]
)
def test_parse_rejects_query_fragment_userinfo_port(text: str) -> None:
    with pytest.raises(ValueError):
        Location.parse(text)


@security
@pytest.mark.parametrize("text", ["file:///a/%2E%2E/b", "ssh://h/a/%2e%2E", "file:///%2E"])
def test_parse_rejects_encoded_dot_segments(text: str) -> None:
    with pytest.raises(ValueError):
        Location.parse(text)


@security
def test_parse_rejects_encoded_nul() -> None:
    with pytest.raises(ValueError):
        Location.parse("file:///a%00b")


@security
@pytest.mark.parametrize("text", ["ssh://%2Doproxy/x", "ssh://a%3Ab/x"])
def test_parse_rejects_percent_in_host(text: str) -> None:
    with pytest.raises(ValueError):
        Location.parse(text)


@security
def test_parse_rejects_ssh_local() -> None:
    with pytest.raises(ValueError):
        Location.parse("ssh://local/a")


@pytest.mark.parametrize("text", ["file:///a%2", "file:///a%zz", "file:///a%FF"])
def test_parse_rejects_bad_percent_and_non_utf8(text: str) -> None:
    with pytest.raises(ValueError):
        Location.parse(text)


def test_parse_scheme_case_insensitive() -> None:
    assert Location.parse("FILE:///a") == L("/a")
    assert Location.parse("SSH://h/a") == L("/a", "h")


# --- uri -----------------------------------------------------------------------


def test_uri_local_and_remote_exact_strings() -> None:
    assert L("/a b/ü").uri() == "file:///a%20b/%C3%BC"
    assert L("/x", "h").uri() == "ssh://h/x"
    assert L("/").uri() == "file:///"


def test_uri_encodes_query_and_fragment_chars() -> None:
    assert L("/a?b#c%").uri() == "file:///a%3Fb%23c%25"


# --- is_within / child -----------------------------------------------------------


def test_is_within_self_and_parent() -> None:
    assert L("/a/b").is_within(L("/a/b"))
    assert L("/a/b/c").is_within(L("/a"))
    assert not L("/a").is_within(L("/a/b"))


@security
def test_is_within_component_not_prefix() -> None:
    assert not L("/a/bc").is_within(L("/a/b"))


@security
def test_is_within_other_host_false() -> None:
    assert not L("/a/b", "h").is_within(L("/a"))


def test_is_within_root_contains_all() -> None:
    assert L("/x/y").is_within(L("/"))


def test_child_appends() -> None:
    assert L("/a").child("b c") == L("/a/b c")
    assert L("/").child("a") == L("/a")


@security
@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "a\0"])
def test_child_rejects_empty_dot_dotdot_slash_nul(name: str) -> None:
    with pytest.raises(ValueError):
        L("/a").child(name)


# --- properties ------------------------------------------------------------------

_component = st.text(
    st.characters(blacklist_categories=("Cs",), blacklist_characters="/\0"), min_size=1, max_size=6
).filter(lambda c: c not in (".", ".."))
_location = st.builds(
    lambda host, parts: Location(HostId(host), PP("/", *parts)),
    st.sampled_from(["local", "h", "box-1.lan"]),
    st.lists(_component, max_size=4),
)


@given(_location)
def test_prop_parse_uri_roundtrip(loc: Location) -> None:
    assert Location.parse(loc.uri()) == loc


@given(_location)
def test_prop_uri_is_canonical(loc: Location) -> None:
    uri = loc.uri()
    assert Location.parse(uri).uri() == uri


def test_parent_is_the_containing_directory_and_root_is_its_own() -> None:
    assert Location.parse("devbox:/a/b").parent == Location.parse("devbox:/a")
    assert Location.parse("/").parent == Location.parse("/")
