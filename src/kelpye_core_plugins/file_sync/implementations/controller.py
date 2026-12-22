"""How ``file-sync`` reacts to a changed file, and its review Commands
(``plugins/file_sync.py``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from kelpye.interfaces.hosts.host import FileTooLarge, HostError, WriteConflict
from kelpye.interfaces.runtime.command import CommandContext, Invocation, command
from kelpye.interfaces.runtime.events import (
    BufferChanged,
    BufferClosed,
    BufferSaved,
    EventRecord,
    FileChangedOnDisk,
    PromptChanged,
    ViewClosed,
    ViewFocused,
)
from kelpye.interfaces.runtime.plugin import PluginApi
from kelpye.interfaces.text.buffer import Buffer, BufferId, DiskFile
from kelpye.interfaces.text.selection import SelectionSet
from kelpye.interfaces.text.text import Position, Range, TextEdit
from kelpye.interfaces.ui.decoration import Span
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.prompt import Candidate, PromptCancelled
from kelpye.interfaces.ui.view import AtCenter, View
from kelpye_core_plugins.file_sync.implementations.merge import HUNKS, Chunk, Kind, merge3, resolve
from kelpye_core_plugins.file_sync.implementations.review import Given, Review, summary
from kelpye_core_plugins.file_sync.interfaces import (
    ACCEPT,
    ACCEPT_ALL,
    DEFER,
    GOTO,
    MAX_DIFF_BYTES,
    NEXT_HUNK,
    PREVIOUS_HUNK,
    PROMPT,
    REJECT,
    REJECT_ALL,
    REVIEW,
    REVIEW_BUFFER,
    DiskReviews,
)

DEBOUNCE = 0.3
"""Seconds a Buffer's file must be quiet before its change is handled."""


class FileSync(DiskReviews):
    def __init__(self, api: PluginApi) -> None:
        self.api = api
        self.reviews: dict[BufferId, Review] = {}
        self._timers: dict[BufferId, asyncio.TimerHandle] = {}
        self._own = api.child("reviews")

    # --- reacting -------------------------------------------------------------------

    def on_file_changed(self, r: EventRecord[FileChangedOnDisk]) -> None:
        self.schedule(r.event.buffer)

    def on_buffer_changed(self, r: EventRecord[BufferChanged]) -> None:
        if r.event.buffer in self.reviews:
            self.schedule(r.event.buffer)

    def schedule(self, buffer: BufferId) -> None:
        """Handle ``buffer``'s file once it has been quiet for ``DEBOUNCE``."""
        timer = self._timers.pop(buffer, None)
        if timer is not None:
            timer.cancel()

        def fire() -> None:
            self._timers.pop(buffer, None)
            self.api.spawn_task(self.handle(buffer), name=f"file-sync {buffer}")

        self._timers[buffer] = asyncio.get_running_loop().call_later(DEBOUNCE, fire)

    async def handle(self, id: BufferId, *, review: bool = False) -> None:
        """Bring the Buffer and its file together, by ``file-sync.prompt``;
        ``review`` opens the review whatever the Setting says.
        """
        api = self.api
        b = api.buffers.get(id)
        if b is None or b.location is None:
            return
        old = self.reviews.get(id)
        if old is not None and old.given is not None:  # the file's own change waits until it is done
            await self.give(b, old.given, old)
            return
        mode = "always" if review else api.settings.get(PROMPT, b)
        try:
            try:
                disk, big = await api.buffers.read_disk(b, max_bytes=api.settings.get(MAX_DIFF_BYTES, b)), False
            except FileTooLarge:
                disk, big = await api.buffers.read_disk(b), True
        except (HostError, OSError) as e:
            self.say(f"{b.name} changed on disk but couldn't be read: {e}", Level.WARNING)
            return
        if api.buffers.get(id) is not b or (old is None and not review and disk.stat == b.disk_stat):
            return
        if disk.stat is None:
            self.drop(id)
            api.buffers.sync(b, disk, str(b.text))
            self.say(f"{b.name} was deleted on disk; saving creates it again", Level.WARNING)
            return
        if disk.codec is None or b.codec is None or mode == "never" or (
                old is None and mode == "on-conflict" and not b.modified):
            self.drop(id)
            api.buffers.sync(b, disk, disk.text)
            self.say(f"{b.name} reloaded from disk")
            return
        if big:
            self.drop(id)
            if b.modified:
                api.spawn_task(self.ask_reload(b, disk), name="file-sync ask")
            else:
                api.buffers.sync(b, disk, disk.text)
                self.say(f"{b.name} reloaded from disk")
            return
        base, mine, version = b.disk_text, str(b.text), b.version
        with api.span("file-sync.merge") as span:
            chunks = await asyncio.to_thread(merge3, str(base) if base is not None else "", mine, disk.text)
            span.set("chunks", len(chunks))
        if api.buffers.get(id) is not b or b.version != version or b.disk_text is not base:
            self.schedule(id)  # changed while merging
            return
        hunks = [c for c in chunks if c.kind in HUNKS]
        if not hunks or (old is None and mode == "on-conflict"
                         and not any(c.kind is Kind.CONFLICT for c in hunks)):
            self.drop(id)
            api.buffers.sync(b, disk, resolve(chunks, lambda i: True))
            if hunks:
                n = len(hunks)
                self.say(f"merged {n} change{'' if n == 1 else 's'} from disk into {b.name} (undo takes "
                         f"{'it' if n == 1 else 'them'} back)")
            return
        new = Review.of(b, disk, version, chunks, preset=mode == "on-conflict",
                        carry=old.carried() if old is not None else {})
        if old is not None:
            new.view, new.client, new.diff = old.view, old.client, old.diff
            new.deferred = old.deferred and disk.stat == old.disk.stat
        self.reviews[id] = new
        self.present(new, force=review)

    async def review(self, buffer: Buffer, base: str, theirs: str, *, title: str) -> None:
        if buffer.location is None or buffer.codec is None:
            raise ValueError(f"{buffer.name} isn't a text file")
        await self.handle(buffer.id)  # the file as it is now, if it just changed
        self.drop(buffer.id)
        await self.give(buffer, Given(title, base, theirs), None)

    async def give(self, b: Buffer, given: Given, old: Review | None) -> None:
        version = b.version
        with self.api.span("file-sync.merge"):
            chunks = await asyncio.to_thread(merge3, given.base, str(b.text), given.theirs)
        if self.api.buffers.get(b.id) is not b or self.reviews.get(b.id) is not old:
            return
        if b.version != version:  # changed while merging
            await self.give(b, given, old)
            return
        new = self._given(b, given, chunks, old)
        if not new.hunks:
            self.drop(b.id)
            self.schedule(b.id)
            return
        self.reviews[b.id] = new
        self.present(new)

    @staticmethod
    def _given(b: Buffer, given: Given, chunks: list[Chunk], old: Review | None) -> Review:
        disk = DiskFile(str(b.disk_text) if b.disk_text is not None else "", b.disk_stat, b.codec)
        new = Review.of(b, disk, b.version, chunks, preset=False, carry=old.carried() if old is not None else {})
        new.given = given
        if old is not None:
            new.view, new.client, new.diff, new.deferred = old.view, old.client, old.diff, old.deferred
        return new

    async def ask_reload(self, b: Buffer, disk: DiskFile) -> None:
        """A modified Buffer whose file is too large to diff."""
        client = self.api.active_client()
        if client is None:
            return
        try:
            reload = await client.prompt.choose(
                f"{b.name} changed on disk and is too large to diff: ",
                [Candidate("reload (lose your edits)", True), Candidate("keep mine", False)])
        except PromptCancelled:
            return
        if self.api.buffers.get(b.id) is b:
            self.api.buffers.sync(b, disk, disk.text if reload is True else str(b.text))

    # --- showing --------------------------------------------------------------------

    def present(self, r: Review, *, force: bool = False) -> None:
        """Show ``r``, or refresh it if shown. Unless ``force``d, a review is
        shown only for the focused View's Buffer, when no prompt is active
        and it wasn't deferred; otherwise the user is told it's waiting.
        """
        if r.view is not None:
            self.render(r)
            return
        client = self.api.active_client()
        if client is None:
            return
        if not force and (r.deferred or client.prompt.active is not None or client.view.buffer is not r.buffer):
            n = len(r.hunks)
            self.say(f"{r.buffer.name} {r.given.title if r.given is not None else 'changed on disk'}: {n} change{'' if n == 1 else 's'} to review ({REVIEW})",
                     Level.WARNING)
            return
        r.deferred = False
        with self._own.acting():  # whoever asked for the review
            r.diff = self.api.buffers.create(f"*disk changes: {r.buffer.name}*", type=REVIEW_BUFFER, listed=False,
                                             read_only=True)
        self.render(r)
        r.client = client
        r.view = client.layout.float(r.diff, AtCenter(), width=0.8, height=0.7, focus=True)
        self.move_to(r, (r.undecided() or [1])[0])

    def render(self, r: Review) -> None:
        diff = r.diff
        if diff is None:
            return
        with self.api.span("file-sync.render") as span:
            text, faces = r.render(r.buffer.name)
            span.set("hunks", len(r.hunks))
        t = diff.text
        last = t.line_count - 1
        with self._own.acting():
            diff.apply([TextEdit(Range(Position(0, 0), Position(last, len(t.line(last)))), text)])
        t = diff.text
        spans = [Span(Range(Position(line, 0), Position(line, len(t.line(line)))), face) for line, face in faces]
        self.api.decoration_layer(diff, "diff").replace(spans, version=diff.version)

    def move_to(self, r: Review, number: int) -> None:
        if r.view is not None and number in r.lines:
            r.view.select(SelectionSet.cursor(Position(r.first_line(number), 0)))

    def drop(self, id: BufferId) -> Review | None:
        """Forget ``id``'s review and close its review Buffer (and Floating View)."""
        r = self.reviews.pop(id, None)
        if r is not None:
            self.close_view(r)
        return r

    def close_view(self, r: Review) -> None:
        diff, r.diff, r.view, r.client = r.diff, None, None, None
        if diff is not None and self.api.buffers.get(diff.id) is diff:
            self.api.buffers.close(diff)

    def say(self, text: str, level: Level = Level.INFO) -> None:
        self.api.notifications.notify(text, level)

    def on_view_focused(self, rec: EventRecord[ViewFocused]) -> None:
        view = self.api.view(rec.event.view)
        r = self.reviews.get(view.buffer.id) if view is not None else None
        if r is not None and r.view is None and not r.deferred:
            self.present(r)

    def on_prompt_changed(self, rec: EventRecord[PromptChanged]) -> None:
        client = self.api.active_client()
        if client is not None and client.prompt.active is None:
            r = self.reviews.get(client.view.buffer.id)
            if r is not None and r.view is None and not r.deferred:
                self.present(r)

    def on_view_closed(self, rec: EventRecord[ViewClosed]) -> None:
        for r in self.reviews.values():
            if r.view is not None and r.view.id == rec.event.view:
                r.deferred = True
                self.close_view(r)

    def on_buffer_gone(self, rec: EventRecord[BufferSaved] | EventRecord[BufferClosed]) -> None:
        """A save or close settles the review of the file's changes; only a close, one another Plugin asked for."""
        r = self.reviews.get(rec.event.buffer)
        if r is not None and r.given is not None and isinstance(rec.event, BufferSaved):
            self.schedule(rec.event.buffer)
            return
        self.drop(rec.event.buffer)
        timer = self._timers.pop(rec.event.buffer, None)
        if timer is not None and isinstance(rec.event, BufferClosed):
            timer.cancel()

    async def guard_save(self, inv: Invocation, next: Callable[[Invocation], Awaitable[Any]]) -> Any:
        """A save refused because the file changed opens that file's review."""
        try:
            return await next(inv)
        except WriteConflict:
            if not inv.unattended:
                b = inv.args.get("buffer")
                try:
                    b = b if b is not None else inv.ctx.view.buffer
                except Exception:
                    b = None
                if b is not None and (b.id in self.reviews or b.disk_changed is not None):
                    await self.open_review(b)
            raise

    async def open_review(self, b: Buffer) -> None:
        r = self.reviews.get(b.id)
        if r is not None:
            self.present(r, force=True)
        else:
            await self.handle(b.id, review=True)

    # --- deciding -------------------------------------------------------------------

    def current(self, ctx: CommandContext) -> Review:
        b = ctx.view.buffer
        for r in self.reviews.values():
            if r.diff is b or r.buffer is b:
                return r
        raise ValueError(f"{b.name} has no disk changes to review")

    def at_point(self, ctx: CommandContext, r: Review, hunk: int | None) -> int:
        if hunk is not None:
            r.chunk(hunk)  # validates
            return hunk
        view = ctx.view
        if view.buffer is r.diff:
            line = view.selections.main.head.line
            if line < len(r.lines) and r.lines[line] is not None:
                return r.lines[line]  # type: ignore[return-value]
        return (r.undecided() or [1])[0]

    def decide(self, ctx: CommandContext, r: Review, numbers: list[int], take: bool) -> None:
        for n in numbers:
            r.decisions[r.chunk(n)] = take
        left = r.undecided()
        if not left:
            self.finish(ctx, r)
            return
        self.render(r)
        after = [n for n in left if n > numbers[-1]]
        self.move_to(r, (after or left)[0])

    def finish(self, ctx: CommandContext, r: Review) -> None:
        b = r.buffer
        if b.version != r.version:  # edited since: merge again, keeping decisions
            if r.given is not None:
                fresh = self._given(b, r.given, merge3(r.given.base, str(b.text), r.given.theirs), r)
            else:
                chunks = merge3(str(b.disk_text) if b.disk_text is not None else "", str(b.text), r.disk.text)
                fresh = Review.of(b, r.disk, b.version, chunks, preset=False, carry=r.carried())
                fresh.view, fresh.client, fresh.diff = r.view, r.client, r.diff
            self.reviews[b.id] = r = fresh
            if r.undecided():
                self.render(r)
                self.move_to(r, r.undecided()[0])
                return
        decisions = [r.decisions[i] for i in r.hunks]
        with self.api.span("file-sync.review") as span:
            span.set("hunks", len(decisions))
            span.set("accepted", sum(1 for d in decisions if d))
            span.set("conflicts", sum(1 for i in r.hunks if r.chunks[i].kind is Kind.CONFLICT))
            self.drop(b.id)
            self.api.buffers.sync(b, r.disk, resolve(r.chunks, lambda i: bool(r.decisions.get(i))))
            if r.given is not None:
                self.schedule(b.id)  # the file may have changed meanwhile
        ctx.notify(f"{b.name}: {summary(decisions, disk=r.given is None)}")

    def commands(self) -> list[Callable[..., Any]]:
        @command(REVIEW, label="review disk changes")
        async def review(ctx: CommandContext, buffer: Buffer) -> None:
            """Review how this Buffer's file changed on disk, hunk by hunk."""
            r = self.reviews.get(buffer.id)
            if r is None and buffer.disk_changed is None:
                ctx.notify(f"{buffer.name} has no disk changes to review")
                return
            await self.open_review(buffer)

        @command(ACCEPT, label="accept disk change")
        def accept(ctx: CommandContext, hunk: int | None = None) -> None:
            """Take the file's lines for ``hunk`` (1-based; default: the one at the cursor)."""
            r = self.current(ctx)
            self.decide(ctx, r, [self.at_point(ctx, r, hunk)], True)

        @command(REJECT, label="reject disk change")
        def reject(ctx: CommandContext, hunk: int | None = None) -> None:
            """Keep the Buffer's lines for ``hunk`` (1-based; default: the one at the cursor)."""
            r = self.current(ctx)
            self.decide(ctx, r, [self.at_point(ctx, r, hunk)], False)

        @command(ACCEPT_ALL, label="accept remaining disk changes")
        def accept_all(ctx: CommandContext) -> None:
            """Take the file's lines for every undecided hunk, and apply the review."""
            r = self.current(ctx)
            self.decide(ctx, r, r.undecided(), True)

        @command(REJECT_ALL, label="reject remaining disk changes")
        def reject_all(ctx: CommandContext) -> None:
            """Keep the Buffer's lines for every undecided hunk, and apply the review."""
            r = self.current(ctx)
            self.decide(ctx, r, r.undecided(), False)

        @command(NEXT_HUNK, label="next disk change")
        def next_hunk(ctx: CommandContext) -> None:
            """Move to the next hunk of the review."""
            r = self.current(ctx)
            self.move_to(r, min(self.at_point(ctx, r, None) + 1, len(r.hunks)))

        @command(PREVIOUS_HUNK, label="previous disk change")
        def previous_hunk(ctx: CommandContext) -> None:
            """Move to the previous hunk of the review."""
            r = self.current(ctx)
            self.move_to(r, max(self.at_point(ctx, r, None) - 1, 1))

        @command(GOTO, label="go to disk change")
        def goto(ctx: CommandContext, hunk: int | None = None) -> None:
            """Defer the review and show ``hunk``'s place in the Buffer."""
            r = self.current(ctx)
            line = r.chunks[r.chunk(self.at_point(ctx, r, hunk))].mine_line
            r.deferred = True
            self.close_view(r)
            target: View | None = next((v for v in ctx.layout.views() if v.buffer is r.buffer), None)
            if target is None:
                target = ctx.layout.active
                target.show(r.buffer)
            ctx.layout.focus(target)
            target.select(SelectionSet.cursor(Position(min(line, r.buffer.text.line_count - 1), 0)))

        @command(DEFER, label="review disk changes later")
        def defer(ctx: CommandContext) -> None:
            """Close the review, leaving the Buffer marked changed on disk."""
            r = self.current(ctx)
            r.deferred = True
            self.close_view(r)
            ctx.notify(f"{r.buffer.name} still has disk changes; {REVIEW} reopens them", Level.WARNING)

        return [review, accept, reject, accept_all, reject_all, next_hunk, previous_hunk, goto, defer]
