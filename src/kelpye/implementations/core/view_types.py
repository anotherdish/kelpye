"""The registered View Types, and keeping Views in registered ones
(``ui/view_type.py``)."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from kelpye.implementations.core.owners import Owner
from kelpye.interfaces.config.scope import GLOBAL, Provenance
from kelpye.interfaces.ui.view import View, ViewId
from kelpye.interfaces.ui.view_type import CORE_VIEW_TYPES, ViewType

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core


@dataclass(eq=False, slots=True)
class _Registered:
    type: ViewType
    owner: Owner | None  # None: the core

    @property
    def source(self) -> str:
        return self.owner.name if self.owner is not None else "core"


class ViewTypesImpl:
    """Implements ``ViewTypes``."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self._types: dict[str, _Registered] = {t.name: _Registered(t, None) for t in CORE_VIEW_TYPES}
        self._held = 0
        self._took: dict[ViewId, tuple[ViewType, ...]] = {}
        """Views that took their initial types while held, and what they got."""

    def get(self, name: str) -> ViewType | None:
        """None too while a parent isn't registered: another Plugin's may have gone."""
        r = self._types.get(name)
        return r.type if r is not None and all(t.name in self._types for t in r.type.lineage) else None

    def all(self) -> Sequence[ViewType]:
        return [t for name in self._types if (t := self.get(name)) is not None]

    def provenance(self, type: ViewType) -> Provenance | None:
        r = self._types.get(type.name)
        return Provenance(r.source, r.type) if r is not None else None

    # --- for the core ---------------------------------------------------------------

    def lineage(self, type: ViewType) -> tuple[ViewType, ...]:
        """The registered lineage of ``type``, for ``ScopeTargets.path_of``; ``type`` alone if it isn't registered."""
        t = self.get(type.name)
        return t.lineage if t is not None else (type,)

    def given(self, type: ViewType) -> ViewType:
        """The registered value of ``type``; ValueError if there is none."""
        if not isinstance(type, ViewType):
            raise TypeError(f"expected a ViewType, not {type.__class__.__name__}")
        t = self.get(type.name)
        if t is None:
            raise ValueError(f"View Type {type.name!r} isn't registered")
        return t

    def register(self, type: ViewType, owner: Owner) -> None:
        """``PluginApi.register_view_type``."""
        if not isinstance(type, ViewType):
            raise TypeError(f"expected a ViewType, not {type.__class__.__name__}")
        name = type.name
        current = self._types.get(name)
        if current is not None and (current.owner is None or current.owner.plugin != owner.plugin):
            raise ValueError(f"View Type {name!r} is registered by {current.source}")
        parent = None
        if type.parent is not None:
            parent = self.get(type.parent.name)
            if parent is None:
                raise ValueError(f"{name!r}'s parent {type.parent.name!r} isn't registered")
        value = ViewType(name, type.label, parent=parent, doc=type.doc)  # ValueError for a cycle
        if current is not None:
            if value.family != current.type.family:
                raise ValueError(f"{name!r} is of the {current.type.family.name} family, and stays in it")
            for n, t in self._rebuilt(value).items():
                self._types[n].type = t
            self.refresh()
            return
        entry = self._types[name] = _Registered(value, owner)

        def release() -> None:
            if self._types.get(name) is entry:
                del self._types[name]
                self.refresh()

        self.core.scopes.own(owner, GLOBAL, release)

    def _rebuilt(self, replaced: ViewType) -> dict[str, ViewType]:
        """``replaced`` and the registered types below it, rebuilt on it;
        ValueError (nothing changed) if a lineage would break."""
        out = {replaced.name: replaced}
        for n, r in self._types.items():  # registration order: parents first
            parent = r.type.parent
            if n != replaced.name and parent is not None and parent.name in out:
                out[n] = ViewType(n, r.type.label, parent=out[parent.name], doc=r.type.doc)
        return out

    def refresh(self) -> None:
        """Give every View the registered values of its types, and the
        initial type of a family whose type is gone."""
        if self._held or self.core.closed:
            return
        for client in self.core.clients.all():
            for view in client.layout.all_views():
                if view.types == self._took.get(view.id):
                    view.take_initial_types()  # what it took may have been from Settings on their way out
                else:
                    view.refresh_types()
        self._took.clear()
        self.core.invalidate()  # a label may have changed

    def took_initial(self, view: View) -> None:
        if self._held:
            self._took[view.id] = view.types

    @contextmanager
    def held(self) -> Generator[None]:
        """Refresh once, at the end (a Plugin unloading, a Reload): a type
        registered again by then is never left."""
        self._held += 1
        try:
            yield
        finally:
            self._held -= 1
            self.refresh()
