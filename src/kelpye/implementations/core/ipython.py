"""The IPython adapter behind the Python Shell (python_shell.py): one
``InteractiveShell`` made safe to run inside the core's process.

Dependency contract (``ipython>=9.19,<10``; a new major needs this module
checked again). We rely on these IPython internals:

- ``InteractiveShell.instance`` (a singleton: ``IPython.display`` and
  ``get_ipython`` find the shell through it), ``run_cell_async`` with
  ``transformed_cell``/``preprocessing_exc_tuple``, ``transform_cell``,
  ``execution_count``, ``events.trigger('post_execute'/'post_run_cell')``
  (``run_cell_async`` doesn't fire them), ``compile._filename_map`` (which
  code objects came from cells), ``input_transformer_manager.check_complete``,
  ``Completer.completions`` with ``provisionalcompleter`` and
  ``rectify_completions``, ``builtin_trap.auto_builtins``.
- Overridable hooks: ``display_pub_class``, ``displayhook_class``
  (``DisplayHook.write_format_data``, ``write_output_prompt``),
  ``_showtraceback`` (what ipykernel overrides), ``init_virtualenv``,
  ``init_prompts``, ``init_builtins``, ``debugger``, ``debugger_cls``, the
  ``show_in_pager`` hook.

Process-wide effects we neutralize:

- ``~/.ipython``: never read or written. The shell gets an explicit
  ``ipython_dir`` and ``profile_dir`` in kelpye's own state directory (0700),
  history is an in-memory SQLite database, and ``InteractiveShell`` itself
  runs no startup files or config files (only IPython's apps do).
- ``~/.cache/jedi``: jedi is off (``Completer.use_jedi = False``).
- ``sys.modules['__main__']`` stays: the namespace is its own module,
  ``sys.modules['__kelpye_repl__']``, which ``close`` removes.
- The singleton: one shell per process. ``create`` raises RuntimeError
  while another core's is open; ``close`` clears it.
- ``sys.ps1``/``ps2``, ``sys.path`` from ``$VIRTUAL_ENV``: not set.
- ``builtins.__IPYTHON__``/``display``: present only while a cell runs
  (the builtin trap), with ``input`` and ``breakpoint`` that raise
  ``StdinNotImplementedError``.
- ``atexit``: the shell's ``atexit_operations`` is unregistered and called
  by ``close`` instead.
- Not neutralized: a ``warnings`` filter that turns IPython's own
  ``ProvisionalCompleterWarning`` into an error.

Output: everything the shell shows goes to the running Evaluation that
``KelpyeShell.live`` returns (python_shell.py routes ``sys.stdout``/``stderr``).
"""

from __future__ import annotations

import atexit
import builtins
import inspect
import json
import os
import re
import sys
import types
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal, NoReturn, Protocol

from IPython.core.builtin_trap import BuiltinTrap
from IPython.core.completer import provisionalcompleter, rectify_completions
from IPython.core.displayhook import DisplayHook
from IPython.core.displaypub import DisplayPublisher
from IPython.core.error import StdinNotImplementedError
from IPython.core.interactiveshell import ExecutionResult, InteractiveShell
from IPython.core.profiledir import ProfileDir
from IPython.display import display
from traitlets.config import Config

from kelpye.interfaces.runtime.python import Completion, Completions, Display, Failure, MimeBundle, Output, Result


class Sink(Protocol):
    """Where a running cell's output goes (python_shell's Evaluation)."""

    def write(self, name: Literal["stdout", "stderr"], text: str) -> None: ...

    def add(self, output: Output) -> None: ...


# --- rich output ---------------------------------------------------------------------------


def bundle(data: Mapping[str, Any]) -> MimeBundle:
    """A MIME bundle with str or bytes values and always ``text/plain``."""
    out: dict[str, str | bytes] = {}
    for mime, value in data.items():
        if isinstance(value, (str, bytes)):
            out[mime] = value
        elif isinstance(value, (dict, list)):
            out[mime] = json.dumps(value, default=str)
        else:
            out[mime] = str(value)
    out.setdefault("text/plain", "")
    return out


class KelpyeDisplayPublisher(DisplayPublisher):
    def publish(self, data: Any, metadata: Any = None, *args: Any, **kwargs: Any) -> None:
        live = _live_of(self.shell)
        if live is None:
            super().publish(data, metadata, *args, **kwargs)
        else:
            live.add(Display(bundle(data)))

    def clear_output(self, wait: bool = False) -> None:
        pass


class KelpyeDisplayHook(DisplayHook):
    def write_output_prompt(self) -> None:
        pass

    def write_format_data(self, format_dict: Any, md_dict: Any = None) -> None:
        live = _live_of(self.shell)
        if live is None:
            super().write_format_data(format_dict, md_dict)
        else:
            live.add(Result(bundle(format_dict)))


def _live_of(shell: object) -> Sink | None:
    return shell.live() if isinstance(shell, KelpyeShell) else None


def _pager(shell: Any, data: Any, start: int = 0, screen_lines: int = 0, pager_cmd: Any = None) -> None:
    """``obj?`` and other paged text: a Display output, never a pager."""
    content = data if isinstance(data, Mapping) else {"text/plain": str(data)}
    live = _live_of(shell)
    if live is None:
        print(content.get("text/plain", ""))
    else:
        live.add(Display(bundle(content)))


def _no_input(*_args: Any, **_kwargs: Any) -> NoReturn:
    raise StdinNotImplementedError("an Evaluation has no input")


# --- the shell -------------------------------------------------------------------------------


class KelpyeShell(InteractiveShell):
    live: Callable[[], Sink | None] = staticmethod(lambda: None)
    """The running Evaluation, where output goes; None outside one."""
    display_pub_class = KelpyeDisplayPublisher  # type: ignore[bad-override]
    displayhook_class = KelpyeDisplayHook  # type: ignore[bad-override]

    def init_virtualenv(self) -> None:
        pass

    def init_prompts(self) -> None:
        pass

    def init_builtins(self) -> None:
        self.builtin_trap = BuiltinTrap(shell=self)
        self.builtin_trap.auto_builtins.update(
            __IPYTHON__=True, display=display, input=_no_input, breakpoint=_no_input)

    def debugger(self, force: bool = False) -> None:
        if force or self.call_pdb:
            _no_input()

    @property
    def debugger_cls(self) -> Any:
        _no_input()

    def _showtraceback(self, etype: Any, evalue: Any, stb: Any) -> None:
        if isinstance(etype, type) and issubclass(etype, BaseException) and etype.__name__ == "CancelledError":
            return  # the Evaluation's status says it was cancelled
        text = "\n".join(stb) if isinstance(stb, list) else str(stb)
        failure = Failure(getattr(etype, "__name__", str(etype)), str(evalue), tuple(text.splitlines()))
        live = self.live()
        if live is None:
            print(text, file=sys.stderr)
        else:
            live.add(failure)


def create(state: Path, user_ns: dict[str, Any], live: Callable[[], Sink | None]) -> KelpyeShell:
    """The process's one shell, with its profile under ``state`` (created
    0700). Raises RuntimeError if another core in this process has one."""
    if InteractiveShell.initialized():
        raise RuntimeError("another IPython shell is running in this process")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(state, 0o700)
    profile = ProfileDir.create_profile_dir(str(state / "profile"))
    config = Config()
    config.HistoryManager.hist_file = ":memory:"
    config.InteractiveShell.colors = "nocolor"
    config.InteractiveShell.autocall = 0
    config.Completer.use_jedi = False
    module = types.ModuleType("__kelpye_repl__")
    module.__dict__.update(user_ns)  # one dict: the cells' globals are its functions' globals
    shell = KelpyeShell.instance(config=config, ipython_dir=str(state), profile_dir=profile, user_module=module)
    atexit.unregister(shell.atexit_operations)
    shell.live = live
    shell.set_hook("show_in_pager", _pager)
    return shell


def close(shell: KelpyeShell) -> None:
    shell.atexit_operations()
    if KelpyeShell.initialized() and KelpyeShell.instance() is shell:
        KelpyeShell.clear_instance()
    name = shell.user_module.__name__
    if sys.modules.get(name) is shell.user_module:
        del sys.modules[name]


async def run(shell: KelpyeShell, code: str, number: int) -> ExecutionResult:
    """Run ``code`` as ``In [number]``."""
    exc: Any = None
    try:
        transformed = shell.transform_cell(code)
    except Exception:  # noqa: BLE001 - reported as the cell's failure, as IPython does
        transformed, exc = code, sys.exc_info()
    shell.execution_count = number
    result = await shell.run_cell_async(
        code, store_history=True, transformed_cell=transformed, preprocessing_exc_tuple=exc)
    shell.events.trigger("post_execute")
    shell.events.trigger("post_run_cell", result)
    return result


def check(shell: KelpyeShell, code: str) -> tuple[Literal["complete", "incomplete", "invalid"], int]:
    status, indent = shell.input_transformer_manager.check_complete(code)
    return status, indent or 0


def cell_on_stack(shell: KelpyeShell, frame: types.FrameType | None) -> bool:
    """Whether code compiled from a cell is running in ``frame`` or its callers."""
    cells = shell.compile._filename_map
    while frame is not None:
        if frame.f_code.co_filename in cells:
            return True
        frame = frame.f_back
    return False


# --- completion --------------------------------------------------------------------------------

_DOTTED = re.compile(r"[^\W\d]\w*(?:\.[^\W\d]\w*)*\Z")
_GUESSED = frozenset({"variable", "attribute", "<unknown>", "instance", "statement"})


def complete(shell: KelpyeShell, code: str, cursor: int) -> Completions:
    with provisionalcompleter():
        found = list(rectify_completions(code, shell.Completer.completions(code, cursor)))
    if not found:
        return Completions(cursor, cursor, ())
    start, end = found[0].start, found[0].end
    return Completions(start, end, tuple(Completion(c.text, _kind(shell, code[:start] + c.text, c.type or "<unknown>")) for c in found))


def _kind(shell: KelpyeShell, completed: str, given: str) -> str:
    """IPython's type, or, for a name it only guessed about, what the name
    holds: found without running any code (no properties, no ``__getattr__``)."""
    if given not in _GUESSED:
        return given
    match = _DOTTED.search(completed)
    if match is None:
        return given
    first, *rest = match.group().split(".")
    missing = object()
    obj = shell.user_ns.get(first, missing)
    if obj is missing:
        obj = vars(builtins).get(first, missing)
    for name in rest:
        if obj is missing:
            break
        try:
            obj = inspect.getattr_static(obj, name)
        except AttributeError:
            obj = missing
    if obj is missing:
        return given
    if inspect.ismodule(obj):
        return "module"
    if inspect.isclass(obj):
        return "class"
    if callable(obj) or isinstance(obj, (staticmethod, classmethod)):
        return "function"
    return "instance"
