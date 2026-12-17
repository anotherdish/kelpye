"""The contract of ``Codec`` (core-internal)."""

from abc import ABC, abstractmethod

import pytest
from hypothesis import given
from hypothesis import strategies as st

from kelpye.implementations.core.interfaces.codec import Codec
from kelpye.interfaces.text.codec import CodecInfo, Newline
from tests.unit.interfaces.text.text_contract import CONTRACT

BOM = b"\xef\xbb\xbf"
security = pytest.mark.security


class CodecContract(ABC):
    @abstractmethod
    def make(self) -> Codec: ...

    def test_empty_is_utf8_lf_no_bom(self) -> None:
        d = self.make().decode(b"")
        assert (d.text, d.info, d.read_only) == ("", CodecInfo("utf-8", Newline.LF, False), False)

    def test_lf_file(self) -> None:
        d = self.make().decode("a\nü\n".encode())
        assert d.text == "a\nü\n" and d.info.newline is Newline.LF and d.reason is None

    def test_crlf_file_normalized_and_recorded(self) -> None:
        d = self.make().decode(b"a\r\nb\r\n")
        assert d.text == "a\nb\n" and d.info.newline is Newline.CRLF and not d.read_only

    def test_crlf_file_keeps_lone_cr(self) -> None:
        d = self.make().decode(b"a\rb\r\n")
        assert d.text == "a\rb\n" and d.info.newline is Newline.CRLF

    def test_no_newline_defaults_lf(self) -> None:
        assert self.make().decode(b"abc").info.newline is Newline.LF

    def test_bom_stripped_and_recorded(self) -> None:
        d = self.make().decode(BOM + b"a")
        assert d.text == "a" and d.info.bom

    def test_bom_only_file(self) -> None:
        d = self.make().decode(BOM)
        assert d.text == "" and d.info.bom

    def test_lone_cr_is_ordinary_char_and_roundtrips(self) -> None:
        c = self.make()
        d = c.decode(b"a\rb\n")
        assert d.text == "a\rb\n" and d.info.newline is Newline.LF
        assert c.encode(d.text, d.info) == b"a\rb\n"

    def test_mixed_endings_keep_cr_and_say_so(self) -> None:
        c = self.make()
        d = c.decode(b"a\r\nb\nc\r\n")
        assert d.text == "a\r\nb\nc\r\n" and d.info.newline is Newline.LF
        assert d.reason and not d.read_only
        assert c.encode(d.text, d.info) == b"a\r\nb\nc\r\n"

    @security
    def test_invalid_utf8_readonly_with_reason(self) -> None:
        d = self.make().decode(b"ok \xff\xfe")
        assert d.read_only and d.reason

    @security
    @pytest.mark.parametrize("data", [b"\xc0\xaf", b"\xed\xa0\x80"])
    def test_overlong_and_surrogate_utf8_readonly(self, data: bytes) -> None:
        assert self.make().decode(data).read_only

    @security
    def test_nul_byte_is_binary_readonly(self) -> None:
        d = self.make().decode(b"abc\x00def")
        assert d.read_only and d.reason

    def test_lossy_text_has_replacements_and_no_surrogates(self) -> None:
        d = self.make().decode(b"a\xffb\xed\xa0\x80")
        assert "�" in d.text
        assert not any(0xD800 <= ord(ch) <= 0xDFFF for ch in d.text)

    def test_encode_restores_crlf_and_bom(self) -> None:
        assert self.make().encode("a\nb", CodecInfo("utf-8", Newline.CRLF, True)) == BOM + b"a\r\nb"

    def test_encode_rejects_unsupported_encoding(self) -> None:
        with pytest.raises(ValueError):
            self.make().encode("a", CodecInfo("no-such-encoding", Newline.LF))

    @security
    @CONTRACT
    @given(st.binary(max_size=64))
    def test_prop_decode_never_raises(self, data: bytes) -> None:
        self.make().decode(data)

    @CONTRACT
    @given(st.booleans(), st.text(st.characters(blacklist_characters="\0", blacklist_categories=("Cs",)), max_size=40))
    def test_prop_roundtrip_bytes(self, bom: bool, text: str) -> None:
        # Any valid UTF-8 without NUL, with any mix of line endings.
        data = (BOM if bom else b"") + text.encode()
        c = self.make()
        d = c.decode(data)
        assert not d.read_only
        assert c.encode(d.text, d.info) == data

    @CONTRACT
    @given(
        st.text(st.characters(blacklist_characters="\0\r", blacklist_categories=("Cs",)), max_size=40).filter(
            lambda t: not t.startswith("﻿")
        ),
        st.sampled_from(Newline),
        st.booleans(),
    )
    def test_prop_encode_decode_text(self, text: str, newline: Newline, bom: bool) -> None:
        c = self.make()
        d = c.decode(c.encode(text, CodecInfo("utf-8", newline, bom)))
        assert d.text == text and d.info.bom == bom
        if "\n" in text:
            assert d.info.newline is newline
