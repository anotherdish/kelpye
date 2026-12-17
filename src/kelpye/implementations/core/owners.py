"""Owners, the running owner and the actor (WP1, runtime kernel).

An ``Owner`` is the unit of cleanup: everything registered or created is
tracked on one, and ``close`` releases it all. Identity is the object; the
name is for display (events, spans, provenance).

Three context variables carry who is running (see
``kelpye.interfaces.runtime.extension``):

- ``_running``: whose code is running. It decides ownership of what is
  created and the read-only owner rule. None outside any core context.
- ``_acting``: an actor override, set by ``acting`` (``ChildRegistrar.acting``)
  and by ``command_body`` (a command run's source).
- ``_unattended``: the caller chose a run with nobody to ask.
- ``_in_command``: a Command function is running (``in_command``).

They are ``contextvars``, so tasks started inside a block inherit them.
Long-lived core tasks are started with a fresh ``contextvars.Context()`` so
they never inherit an actor (``Core.spawn_detached``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import count

from kelpye.interfaces.config.scope import Layer
from kelpye.interfaces.config.settings import ConfigurationRefused
from kelpye.interfaces.runtime.command import Unattended

log = logging.getLogger("kelpye.core")

_CHILD_NAME = re.compile(r"[a-z0-9-]+")
_created = count(1)

STACK_ORDER: dict[Layer, int] = {"user": 0, "workspace": 1, "configured": 2, "plugin": 3, "default": 4}
"""Layers in stack order, the highest first (config/scope.py ``Layer``)."""

CONFIG_OWNERS = frozenset({"user", "system"})
"""Root owners whose code is the user's config code: ``init.py`` and ``system-init.py``."""


class Owner:
    """A Plugin, Extension instance, sub-owner or the ``user`` Plugin."""

    __slots__ = ("_children", "_releases", "_seq", "agent_session", "closed", "label", "layer", "name", "parent",
                 "plugin", "tree_key")

    def __init__(self, name: str, *, plugin: str | None = None, label: str | None = None,
                 parent: Owner | None = None, agent_session: bool = False, layer: Layer = "plugin") -> None:
        self.name = name
        self.plugin = plugin if plugin is not None else name
        self.parent = parent
        self.layer: Layer = layer
        """The ``Layer`` of its Setting values and Keymaps (config/scope.py)."""
        self.tree_key: tuple[int, ...] = (*parent.tree_key, -next(_created)) if parent is not None else ()
        """Its place among its Plugin's owners: ``rank_key``."""
        self.label = label if label is not None else (parent.label if parent is not None else None)
        # An Agent Session, or a descendant of one: kept out of the Configuration.
        self.agent_session = agent_session or (parent is not None and parent.agent_session)
        self.closed = False
        self._children: dict[object, Owner] = {}
        self._releases: dict[int, Callable[[], object]] = {}
        self._seq = count()

    def __repr__(self) -> str:
        return f"Owner({self.name!r})"

    def __str__(self) -> str:
        return self.name

    @property
    def is_user(self) -> bool:
        """The ``user`` Plugin itself; its children don't count as the user."""
        return self.name == "user" and self.parent is None

    @property
    def is_config(self) -> bool:
        """The ``user`` Plugin or the ``system`` owner itself: what runs
        ``init.py`` or ``system-init.py``."""
        return self.parent is None and self.name in CONFIG_OWNERS

    @property
    def rank_key(self) -> tuple[int, ...]:
        """Order among one Plugin's owners, first first: children before
        their parent, the newest child first (``Layer``)."""
        return (*self.tree_key, 0)

    def _child_layer(self) -> Layer:
        """A child's Layer: its parent's, except the ``user`` Plugin's children are ``"plugin"``."""
        return "plugin" if self.is_user else self.layer

    def child(self, name: str, label: str | None = None, *, agent_session: bool = False,
              preset: bool = False) -> Owner:
        """A sub-owner ``"{self.name}:{name}"`` (``Registrar.child``); a
        ``preset`` one is in the ``"configured"`` Layer (``PluginApi.preset``)."""
        if not isinstance(name, str) or not _CHILD_NAME.fullmatch(name):
            raise ValueError(f"invalid child name {name!r}: expected [a-z0-9-]+")
        if name in self._children:
            raise ValueError(f"child {name!r} of {self.name} is in use")
        layer: Layer = "configured" if preset else self._child_layer()
        return self._add_child(name, Owner(f"{self.name}:{name}", plugin=self.plugin, label=label, parent=self,
                                           agent_session=agent_session, layer=layer))

    def instance(self, display: str) -> Owner:
        """An unnamed sub-owner with a free display name, e.g. an Extension
        instance ``"{plugin}/{extension}"``. Several may share ``display``.
        """
        return self._add_child(object(), Owner(display, plugin=self.plugin, parent=self, layer=self._child_layer()))

    def _add_child(self, key: object, child: Owner) -> Owner:
        if self.closed:
            child.closed = True  # a closed owner can't gain live children
            return child
        self._children[key] = child
        child.track(lambda: self._children.pop(key, None))
        return child

    def track(self, release: Callable[[], object]) -> Callable[[], None]:
        """Run ``release`` when this owner closes. Returns ``untrack``, which
        forgets it without running it. On a closed owner ``release`` runs at
        once, so nothing registered after closing outlives the owner.
        """
        if self.closed:
            _safe(release, self)
            return _noop
        key = next(self._seq)
        self._releases[key] = release

        def untrack() -> None:
            self._releases.pop(key, None)

        return untrack

    def within(self, other: Owner | None) -> bool:
        """True if this owner is ``other`` or one of its descendants."""
        node: Owner | None = self
        while node is not None:
            if node is other:
                return True
            node = node.parent
        return False

    def close(self) -> None:
        """Close children newest first, then run releases newest first.
        Each failure is logged and doesn't stop the rest. Idempotent.
        """
        if self.closed:
            return
        self.closed = True
        for child in reversed(list(self._children.values())):
            child.close()
        while self._releases:
            _, release = self._releases.popitem()
            _safe(release, self)


def _noop() -> None:
    return None


def _safe(release: Callable[[], object], owner: Owner) -> None:
    try:
        release()
    except Exception:  # noqa: BLE001 - one failed release must not stop cleanup
        log.exception("cleanup for %s failed", owner.name)


# --- running owner and actor ----------------------------------------------------

_running: ContextVar[Owner | None] = ContextVar("kelpye.running", default=None)
_acting: ContextVar[Owner | None] = ContextVar("kelpye.acting", default=None)
_unattended: ContextVar[bool] = ContextVar("kelpye.unattended", default=False)
_in_command: ContextVar[bool] = ContextVar("kelpye.in_command", default=False)

config_file: ContextVar[str | None] = ContextVar("kelpye.config_file", default=None)
"""The user config file running now (``"system-init.py"`` or ``"init.py"``),
recorded with the Setting values and key bindings it makes, for provenance.
"""

secret_input: ContextVar[bool] = ContextVar("kelpye.secret_input", default=False)
"""Set while a Client's input is handled with a secret prompt active. Read by
``Core.publish`` (drops Events) and the tracer (records nothing).
"""


def running() -> Owner | None:
    return _running.get()


def actor() -> Owner | None:
    return _acting.get() or _running.get()


def actor_name() -> str:
    a = actor()
    return a.name if a is not None else "user"


@contextmanager
def run_as(owner: Owner | None) -> Generator[None]:
    """Run the enclosed code as ``owner``'s own code, with no actor override."""
    r = _running.set(owner)
    a = _acting.set(None)
    try:
        yield
    finally:
        _acting.reset(a)
        _running.reset(r)


@contextmanager
def acting(owner: Owner) -> Generator[None]:
    """``ChildRegistrar.acting``: ``owner`` is both running owner and actor."""
    r = _running.set(owner)
    a = _acting.set(owner)
    try:
        yield
    finally:
        _acting.reset(a)
        _running.reset(r)


@contextmanager
def unattended_ctx(flag: bool) -> Generator[None]:
    if not flag:
        yield
        return
    u = _unattended.set(True)
    try:
        yield
    finally:
        _unattended.reset(u)


def is_unattended() -> bool:
    return _unattended.get()


def in_command() -> bool:
    """Whether a Command function is running: a run started now is nested
    in it (Agent Permissions check only an agent's runs that aren't, or are chosen)."""
    return _in_command.get()


@contextmanager
def command_function() -> Generator[None]:
    """Around a Command function's call (``in_command``)."""
    token = _in_command.set(True)
    try:
        yield
    finally:
        _in_command.reset(token)


def session_of(owner: Owner) -> Owner | None:
    """The Agent Session ``owner`` is or acts for: its outermost ancestor
    marked ``agent_session``. None for an owner outside any session."""
    found = None
    node: Owner | None = owner
    while node is not None and node.agent_session:
        found, node = node, node.parent
    return found


def check_configuration_write(what: str, exception: Callable[[Owner], bool] | None = None) -> None:
    """The Configuration layer's one check: raises
    ConfigurationRefused when the actor is an Agent Session or acts for
    one, whatever its Agent Permissions allow (runtime/agent.py), unless
    ``exception(session)`` allows this write (the agent exception,
    ui/chrome.py).
    """
    a = actor()
    if a is None or not a.agent_session:
        return
    session = session_of(a)
    if exception is not None and session is not None and exception(session):
        return
    raise ConfigurationRefused(f"{a.name} is an Agent Session and can't change the configuration ({what})")


def check_may_ask() -> None:
    """Raises Unattended in a run its caller chose to be unattended."""
    if _unattended.get():
        raise Unattended("this run can't ask the user")


@contextmanager
def command_body(owner: Owner | None, source: Owner | None) -> Generator[None]:
    """A command function's body: it runs as the registering ``owner``
    (ownership, the read-only owner rule) while the run's ``source`` stays
    the actor (Event sources, Span owners).
    """
    r = _running.set(owner)
    a = _acting.set(source)
    try:
        yield
    finally:
        _acting.reset(a)
        _running.reset(r)
