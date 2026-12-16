"""The Client's screen state (desktop interfaces/screen.py). Qt-free."""

from __future__ import annotations

import hashlib

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from kelpye.desktop.interfaces.screen import Damage, Decode, new_screen
from kelpye.interfaces.ui.client import (
    MAX_COLS,
    MAX_ROWS,
    AssetChunk,
    AssetError,
    AssetRequest,
    EmbedClose,
    EmbedGone,
    EmbedOpen,
    EmbedReady,
    Exit,
    Frame,
    Line,
    OpenBrowser,
    Rect,
    Run,
    ViewFrame,
)
from kelpye.interfaces.ui.embed import MAX_ASSET_BYTES, EmbedId
from tests.helpers import V1, V2, frame, image, png

E = EmbedId("e1")
PNG = png()
SHA = hashlib.sha256(PNG).hexdigest()
CLIP = Rect(2, 4, 10, 5)


# --- damage -------------------------------------------------------------------------


def test_the_first_frame_damages_everything() -> None:
    s = new_screen()
    s.apply(frame({0: "a"}))
    assert s.take_damage().full
    assert s.take_damage() == Damage()


def test_changing_one_line_damages_only_its_row() -> None:
    s = new_screen()
    s.apply(frame({0: "a", 1: "b"}))
    s.take_damage()
    s.apply(frame({0: "a", 1: "c"}, id=2))
    assert s.take_damage() == Damage((Rect(1, 0, 80, 1),))
    assert s.frame is not None and s.frame.frame_id == 2


def test_a_moved_float_damages_its_old_and_new_areas() -> None:
    def float_at(left: int) -> ViewFrame:
        return ViewFrame(V2, Rect(3, left, 10, 2), 1, (Line(0, -1, (Run("hi", 1),)),), Rect(3, left, 10, 2))

    s = new_screen()
    s.apply(frame(floats=(float_at(5),)))
    s.take_damage()
    s.apply(frame(floats=(float_at(20),)))
    assert set(s.take_damage().rects) == {Rect(3, 5, 10, 2), Rect(3, 20, 10, 2)}


def test_non_screen_messages_change_nothing() -> None:
    s = new_screen()
    s.apply(frame())
    s.take_damage()
    assert s.apply(Exit("bye")) == ()
    assert s.take_damage() == Damage()


# --- Image Embeds --------------------------------------------------------------------


def placed(id: int = 1, view=V1, embed: str = "e1") -> Frame:  # type: ignore[no-untyped-def]
    return frame(id=id, embeds=((embed, view, CLIP),))


def fetched(s) -> list[Decode]:  # type: ignore[no-untyped-def]
    assert s.apply(image("e1", PNG)) == []
    assert s.apply(placed()) == [AssetRequest(SHA)]
    assert s.apply(AssetChunk(SHA, PNG[:10])) == []
    assert s.apply(AssetChunk(SHA, PNG[10:])) == []
    return list(s.take_decodes())


def test_a_placed_image_is_requested_once_decoded_and_reported_ready() -> None:
    s = new_screen()
    assert fetched(s) == [Decode(SHA, "image/png", PNG)]
    assert s.apply(placed(2)) == []  # already asked for
    assert s.images() == {}
    assert s.decoded(SHA, None) == [EmbedReady(E, V1, 1)]
    assert s.images() == {E: SHA}
    assert CLIP in s.take_damage().rects


def test_placing_a_decoded_image_in_another_view_is_ready_at_once() -> None:
    s = new_screen()
    fetched(s)
    s.decoded(SHA, None)
    assert s.apply(frame(id=3, embeds=(("e1", V1, CLIP), ("e1", V2, CLIP)), floats=(
        ViewFrame(V2, Rect(0, 0, 5, 5), 0, (), Rect(0, 0, 5, 5)),))) == [EmbedReady(E, V2, 1)]


def test_a_higher_revision_abandons_the_old_one() -> None:
    s = new_screen()
    fetched(s)
    other = png(2, 1)
    other_sha = hashlib.sha256(other).hexdigest()
    assert s.apply(image("e1", other, revision=2)) == [AssetRequest(other_sha)]
    assert s.decoded(SHA, None) == []  # the old asset is forgotten
    assert s.apply(image("e1", PNG, revision=1)) == []  # a lower revision is ignored
    s.apply(AssetChunk(other_sha, other))
    assert [d.sha256 for d in s.take_decodes()] == [other_sha]
    assert s.decoded(other_sha, None) == [EmbedReady(E, V1, 2)]


def test_closing_one_instance_or_the_whole_embed() -> None:
    s = new_screen()
    fetched(s)
    s.decoded(SHA, None)
    s.apply(EmbedClose(E, V1))
    assert s.images() == {E: SHA}
    assert s.apply(placed(4)) == [EmbedReady(E, V1, 1)]  # a new instance
    s.apply(EmbedClose(E))
    assert s.images() == {}
    assert s.apply(placed(5)) == []  # an Embed never declared again isn't drawn


def test_a_decode_failure_ends_every_instance() -> None:
    s = new_screen()
    fetched(s)
    assert s.decoded(SHA, "can't decode") == [EmbedGone(E, V1, "can't decode")]
    assert s.images() == {}


def test_a_kind_other_than_image_is_refused() -> None:
    s = new_screen()
    s.apply(EmbedOpen(E, 1, "a page", OpenBrowser("https://example.com")))
    assert s.apply(placed()) == [EmbedGone(E, V1, "unsupported")]


@pytest.mark.security
@pytest.mark.parametrize(
    "msg",
    [
        image("e1", PNG, path="/etc/passwd"),
        image("e1", PNG, path="a/../../b.png"),
        image("e1", PNG, size=MAX_ASSET_BYTES + 1),
        image("e1", PNG, media_type="image/gif"),
        image("e1", PNG, media_type="image/svg+xml"),
        image("e1", PNG, sha256="ABC"),
    ],
)
def test_an_embed_breaking_the_asset_rules_is_refused(msg: EmbedOpen) -> None:
    s = new_screen()
    s.apply(msg)
    [gone] = s.apply(placed())
    assert isinstance(gone, EmbedGone) and (gone.embed, gone.view) == (E, V1)
    assert s.take_decodes() == []


@pytest.mark.security
def test_a_hash_mismatch_is_refused() -> None:
    s = new_screen()
    s.apply(image("e1", PNG, sha256="0" * 64))
    s.apply(placed())
    assert s.apply(AssetChunk("0" * 64, PNG)) == [EmbedGone(E, V1, "asset hash mismatch")]
    assert s.take_decodes() == []


@pytest.mark.security
def test_chunks_past_the_size_are_refused() -> None:
    s = new_screen()
    s.apply(image("e1", PNG, size=4))
    s.apply(placed())
    assert s.apply(AssetChunk(SHA, PNG)) == [EmbedGone(E, V1, "asset is larger than its size")]


@pytest.mark.security
def test_data_that_isnt_the_declared_type_is_refused() -> None:
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    s = new_screen()
    s.apply(image("e1", svg))
    s.apply(placed())
    [gone] = s.apply(AssetChunk(hashlib.sha256(svg).hexdigest(), svg))
    assert isinstance(gone, EmbedGone) and gone.reason == "asset isn't its declared type"


@pytest.mark.security
def test_an_asset_error_ends_the_instance() -> None:
    s = new_screen()
    s.apply(image("e1", PNG))
    s.apply(placed())
    assert s.apply(AssetError(SHA, "no")) == [EmbedGone(E, V1, "no")]


def test_chunks_for_an_asset_nobody_wants_are_ignored() -> None:
    s = new_screen()
    assert s.apply(AssetChunk(SHA, PNG)) == []
    assert s.take_decodes() == []


# --- fuzzing ---------------------------------------------------------------------------

ints = st.integers(-(2**31), 2**31 - 1)
u32 = st.integers(0, 2**32 - 1)
rects = st.builds(Rect, ints, ints, u32, u32)
runs = st.lists(st.builds(Run, st.text(max_size=5), st.just(0)), max_size=2).map(tuple)
views = st.builds(
    ViewFrame, st.sampled_from([V1, V2]), rects, st.just(0),
    st.lists(st.builds(Line, u32, st.integers(-1, 5), runs), max_size=3).map(tuple),
)


@st.composite
def frames(draw: st.DrawFn) -> Frame:
    base = frame()
    return Frame(draw(u32), draw(u32), base.styles, tuple(draw(st.lists(views, max_size=2))), draw(views), V1,
                 base.font, floats=tuple(draw(st.lists(views, max_size=2))))


@pytest.mark.security
@settings(max_examples=200)
@given(st.lists(frames(), min_size=1, max_size=4))
def test_any_frames_apply_and_damage_stays_inside_the_window(sequence: list[Frame]) -> None:
    s = new_screen()
    for f in sequence:
        s.apply(f)
        for r in s.take_damage().rects:
            assert 0 <= r.top and r.top + r.height <= MAX_ROWS
            assert 0 <= r.left and r.left + r.width <= MAX_COLS
            assert r.width > 0 and r.height > 0
