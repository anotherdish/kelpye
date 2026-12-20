"""The bundled ``notify`` Plugin's contract: toasts for the core's
notifications (``ui/notification.py``).

The Plugin presents notifications (``PluginApi.present_notifications``)
while it is enabled, so ``TIMED`` and ``MANUAL`` notifications leave the Echo Area
and are drawn here; ``TRANSIENT`` ones stay in the Echo Area.

The stack. Each Client gets at most one Floating View showing that
Client's unlisted ``TOASTS`` Buffer, anchored at ``notify.corner`` of the
screen (``AtCorner(corner)``), unfocusable, so it never takes keys or
focus. It shows the Client's live non-``TRANSIENT`` notifications
(``history(live=True, client=client)``), newest nearest the corner, at most
``notify.max_visible``; when more are live, a last row ``+N more`` counts
the rest. The float follows every ``Notified`` and
``NotificationAcknowledged``, and closes when none are live.

A toast is a header row: its ``origin``, drawn by the core
(``decoration.OriginLabel``) so no notification text can pass for it, then
the title, if any. Then at
most ``notify.max_lines`` rows of the body wrapped at ``notify.width``
columns; a cut body ends in ``…``. Control and bidi characters are never
drawn. The whole toast is drawn in ``notify-{level}`` over ``notify``;
the body's own faces apply on top.

Mouse. A click on a toast runs ``CLICK``, which opens it
(``notification-open``): its full body in a read-only Buffer, and
acknowledged as ``USER``.
"""

from __future__ import annotations

from typing import Any

from kelpye.interfaces.config.settings import Setting
from kelpye.interfaces.core_defaults import ACKNOWLEDGE_ALL_NOTIFICATIONS, OPEN_NOTIFICATION, SHOW_NOTIFICATIONS
from kelpye.interfaces.core_settings import face
from kelpye.interfaces.text.buffer_type import SPECIAL, BufferType
from kelpye.interfaces.ui.keymap import KeyBind, KeyEntry, KeyPrefix
from kelpye.interfaces.ui.notification import Level
from kelpye.interfaces.ui.style import Style
from kelpye.interfaces.ui.view import Corner

PLUGIN = "notify"
TOASTS = BufferType("notify-toasts", "Toasts", parent=SPECIAL,
                    doc="A Client's stack of live notifications; drawn by the notify Plugin.")

CLICK = "notify--click"  # applies_to TOASTS: open the toast under the pointer

LEADER_KEYBINDS: tuple[KeyEntry, ...] = (
    KeyPrefix("n", "notifications"),
    KeyBind("n o", OPEN_NOTIFICATION),
    KeyBind("n a", ACKNOWLEDGE_ALL_NOTIFICATIONS),
    KeyBind("n h", SHOW_NOTIFICATIONS),
)
TOAST_KEYS: tuple[KeyEntry, ...] = (KeyBind("<mouse-1>", CLICK),)  # bound at TOASTS


def _at_least_one(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("must be a whole number of at least 1")
    return value


CORNER: Setting[Corner] = Setting("notify.corner", Corner, Corner.TOP_RIGHT,
                                  "The screen corner the toasts stack from.", read_at="global")
MAX_VISIBLE: Setting[int] = Setting("notify.max_visible", int, 5, "The most toasts shown at once.",
                                    read_at="global", validate=_at_least_one)
WIDTH: Setting[int] = Setting("notify.width", int, 40, "Toast width in columns.",
                              read_at="global", validate=_at_least_one)
MAX_LINES: Setting[int] = Setting("notify.max_lines", int, 3, "The most body rows a toast shows.",
                                  read_at="global", validate=_at_least_one)
SETTINGS = (CORNER, MAX_VISIBLE, WIDTH, MAX_LINES)

FACE = face("notify", Style(inherit=("surface",)), "Every toast.")
LEVEL_FACES: dict[Level, Setting[Style]] = {
    Level.INFO: face("notify-info", Style(inherit=("notify",)), "An info toast."),
    Level.SUCCESS: face("notify-success", Style(inherit=("notify",)), "A success toast."),
    Level.WARNING: face("notify-warning", Style(inherit=("notify",)), "A warning toast."),
    Level.ERROR: face("notify-error", Style(inherit=("notify",)), "An error toast."),
}
FACES = (FACE, *LEVEL_FACES.values())
