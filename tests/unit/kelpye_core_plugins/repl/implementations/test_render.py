"""How the Console draws an Evaluation and what agent-python-eval returns for
one: pure functions of the Evaluation."""

from __future__ import annotations

from kelpye.interfaces.runtime.python import Display, Evaluation, Failure, Result, Stream
from kelpye.interfaces.ui.embed import Image, Page
from kelpye_core_plugins.repl.implementations.render import block
from kelpye_core_plugins.repl.implementations.tools import eval_result
from tests.unit.interfaces.ui.test_read_embed import PNG


def ev(code: str = "x", *outputs: object, status: str = "ok", label: str | None = None) -> Evaluation:
    return Evaluation(3, code, "core:console", label, status, tuple(outputs))  # type: ignore[arg-type]


def test_a_block_is_the_code_its_outputs_and_a_blank_line() -> None:
    got = block(ev("print('a')\n1", Stream("stdout", "a\nb"), Stream("stdout", "c\n"), Result({"text/plain": "1"})))
    assert got.text == "In [3]: print('a')\n   ...: 1\na\nbc\nOut[3]: 1\n\n"


def test_a_block_shows_the_owner_label_queued_and_an_ended_status() -> None:
    assert block(ev(label="agent:x#1", status="queued")).text.startswith("In [3] agent:x#1 (queued): x\n")
    assert block(ev(status="cancelled")).text == "In [3]: x\n[cancelled]\n\n"


def test_a_failure_is_its_traceback_else_ename_and_evalue() -> None:
    assert "  line 1\nE: v" in block(ev("x", Failure("E", "v", ("  line 1", "E: v")))).text
    assert block(ev("x", Failure("E", "v", ()))).text == "In [3]: x\nE: v\n\n"


def test_images_and_html_are_rich_with_text_plain_as_alt() -> None:
    got = block(ev("x", Display({"text/plain": "alt-a", "image/png": PNG}),
                   Result({"text/plain": "alt-b", "text/html": "<b>b</b>"})))
    [img, page] = got.rich
    assert isinstance(img.content, Image) and img.content.alt == "alt-a" and (img.line, img.output) == (1, 0)
    assert isinstance(page.content, Page) and page.content.scripts and page.content.alt == "alt-b"
    assert got.text.split("\n")[page.line] == "Out[3]: alt-b"


def test_eval_result_keeps_the_end_of_output_and_says_how_much_went() -> None:
    out, images = eval_result(ev("x", Stream("stdout", "abcdef"), Display({"text/plain": "g"})), 4)
    assert (out["output"], out["cut"], out["result"], out["error"]) == ("efg\n", 4, None, None)
    assert images == []


def test_eval_result_returns_images_of_displays_and_the_result() -> None:
    out, images = eval_result(ev("x", Display({"text/plain": "a", "image/png": PNG}),
                                 Result({"text/plain": "b", "image/png": PNG})), 100)
    assert out["result"] == "b" and [i.data for i in images] == [PNG, PNG]
