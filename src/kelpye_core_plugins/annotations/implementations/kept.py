"""The annotations and the live Walkthrough over a Reload (``PluginApi.keep``):
the store's own records as JSON, checked by their types on the way in."""

from __future__ import annotations

import json
from dataclasses import dataclass

from pydantic import TypeAdapter, ValidationError

from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.ui.notification import Level
from kelpye_core_plugins.annotations.implementations.store import AnnotationsStore, Entry, OriginRecord
from kelpye_core_plugins.annotations.implementations.walkthrough import SavedWalkthrough, WalkthroughsService
from kelpye_core_plugins.annotations.interfaces.service import Origin


@dataclass(frozen=True, slots=True)
class Kept:
    """Each part is JSON of its own, so one that can't be read loses only itself."""

    seq: int  # the last id given: none is used again
    origins: dict[str, str]
    entries: list[str]
    walkthrough: str | None


@dataclass(frozen=True, slots=True)
class KeptOrigin:
    origin: Origin
    visible: bool


def keep(api: PluginApi, store: AnnotationsStore, walks: WalkthroughsService) -> None:
    # Made now: in ``save`` this load's modules are out of sys.modules.
    whole, origin, entry, walkthrough = (
        TypeAdapter(Kept), TypeAdapter(KeptOrigin), TypeAdapter(Entry), TypeAdapter(SavedWalkthrough))

    def save() -> bytes:
        store.handed_over = True
        live = walks.saved()
        return whole.dump_json(Kept(
            store.seq,
            {key: _dump(origin, KeptOrigin(o.origin, o.visible)) for key, o in store.records.items()},
            [_dump(entry, e) for e in store.entries.values()],
            _dump(walkthrough, live) if live is not None else None))

    before = api.keep(save)
    if before is None:
        return
    try:
        kept = whole.validate_json(before)
    except ValidationError:
        api.notifications.notify("the notes from before this Reload are lost: this version can't read them", Level.WARNING)
        return
    records = {key: OriginRecord(o.origin, o.visible) for key, text in kept.origins.items()
               if (o := _read(origin, text)) is not None}
    entries = [e for text in kept.entries if (e := _read(entry, text)) is not None and e.key in records]
    live = _read(walkthrough, kept.walkthrough) if kept.walkthrough is not None else None
    if live is None or not {e.id for e in entries}.issuperset(live.steps):
        live, entries = None, [e for e in entries if e.walkthrough is None]
    if lost := len(kept.entries) - len(entries):
        api.notifications.notify(f"{lost} of {len(kept.entries)} notes are lost: they couldn't be kept over this Reload",
                                 Level.WARNING)
    store.restore(records, entries, kept.seq)
    if live is not None:
        walks.restore(live)


def _dump[T](adapter: TypeAdapter[T], value: T) -> str:
    """ASCII, so a file name that isn't UTF-8 fails its own ``_read`` and not the rest."""
    return json.dumps(adapter.dump_python(value, mode="json", by_alias=True))


def _read[T](adapter: TypeAdapter[T], text: str) -> T | None:
    try:
        return adapter.validate_json(text)
    except ValidationError:
        return None


__all__ = ["keep"]
