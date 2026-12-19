"""``$/progress`` as notifications: shown after ``PROGRESS_DELAY``,
updated at most every ``PROGRESS_INTERVAL``, acknowledged at the end."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from lsprotocol import types as lsp

from kelpye.interfaces.ui.notification import Ack, Level, Notification
from kelpye_core_plugins.lsp.implementations.client import LspClient
from kelpye_core_plugins.lsp.implementations.log import clean
from kelpye_core_plugins.lsp.interfaces.client import PROGRESS_DELAY, PROGRESS_INTERVAL

MAX_TOKEN = 100
"""The most characters of a token used in a notification key."""
MAX_TEXT = 500


@dataclass
class _Work:
    key: str
    title: str
    message: str | None = None
    percentage: int | None = None
    shown: Notification | None = None
    shown_at: float = 0.0
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)


class Progress:
    def __init__(self, client: LspClient) -> None:
        self._client = client
        self._work: dict[int | str, _Work] = {}
        client.on_notification("$/progress", lsp.ProgressParams, self._progress)

    def clear(self) -> None:
        """The run ended: its progress with it."""
        for token in list(self._work):
            self._end(token)

    def _progress(self, params: lsp.ProgressParams) -> None:
        kind = params.value.get("kind") if isinstance(params.value, dict) else None
        try:
            if kind == "begin":
                begin = self._client.structure(params.value, lsp.WorkDoneProgressBegin)
                self._end(params.token)
                work = self._work[params.token] = _Work(f"progress:{str(params.token)[:MAX_TOKEN]}", begin.title,
                                                        begin.message, begin.percentage)
                work.timer = asyncio.get_running_loop().call_later(PROGRESS_DELAY, self._show, params.token)
            elif kind == "report" and (work := self._work.get(params.token)) is not None:
                report = self._client.structure(params.value, lsp.WorkDoneProgressReport)
                work.message = report.message if report.message is not None else work.message
                work.percentage = report.percentage if report.percentage is not None else work.percentage
                if work.shown is not None and work.timer is None:
                    wait = work.shown_at + PROGRESS_INTERVAL - time.monotonic()
                    work.timer = asyncio.get_running_loop().call_later(max(wait, 0), self._show, params.token)
            elif kind == "end":
                self._end(params.token)
        except ValueError:
            self._client.log.line("dropped a malformed $/progress notification")

    def _show(self, token: int | str) -> None:
        work = self._work.get(token)
        if work is None:
            return
        work.timer = None
        text = work.title + (f": {work.message}" if work.message else "")
        if work.percentage is not None:
            text += f" ({work.percentage}%)"
        ui = self._client.ui
        with ui.acting():
            work.shown = ui.notifications.notify(clean(text[:MAX_TEXT]), Level.INFO, key=work.key, ack=Ack.MANUAL)
        work.shown_at = time.monotonic()

    def _end(self, token: int | str) -> None:
        work = self._work.pop(token, None)
        if work is None:
            return
        if work.timer is not None:
            work.timer.cancel()
        if work.shown is not None:
            ui = self._client.ui
            with ui.acting():
                ui.notifications.acknowledge(work.shown.id)
