"""Your kelpye configuration: kelpye runs activate(api) when it starts, and
again on M-x config-reload.

It runs the starter configuration (kelpye_core_plugins/starter.py), which
enables the bundled Plugins, binds the keys they offer and allows agents what
they offer, and follows it as kelpye is updated. What you write after that
line wins: bind or unbind a key, set a Setting, disable a Plugin. M-m h k
describes a key and M-m h v a Setting, each with the file and line that made
it, the starter's or yours.
"""

from __future__ import annotations

from kelpye.interfaces.core_defaults import FILE, LEADER  # noqa: F401
from kelpye.interfaces.core_settings import (  # noqa: F401
    AGENT_PERMISSIONS,
    DOCK_RIGHT_SIZE,
    REGION,
)
from kelpye.interfaces.runtime.harness import Harness  # noqa: F401
from kelpye.interfaces.runtime.plugin import UserApi
from kelpye.interfaces.text.buffer_type import HARNESS  # noqa: F401
from kelpye.interfaces.ui.keymap import KeyBind  # noqa: F401
from kelpye.interfaces.ui.view import Region  # noqa: F401
from kelpye_core_plugins import AssistantPlugin, BrowserPlugin, BufferlinePlugin, EvilPlugin, starter  # noqa: F401
from kelpye_core_plugins.assistant.interfaces import HARNESSES  # noqa: F401
from kelpye_core_plugins.assistant.interfaces.harnesses import ClaudeCode, Codex  # noqa: F401
from kelpye_core_plugins.editing.interfaces.commands import buffer_save  # noqa: F401
from kelpye_core_plugins.evil.interfaces import NORMAL  # noqa: F401
from kelpye_core_plugins.lang.interfaces.buffer_types import CPP, GO, JAVASCRIPT, PROTO, PYTHON, RUST, TYPESCRIPT, C  # noqa: F401
from kelpye_core_plugins.lsp.interfaces import LANGUAGE_SERVERS  # noqa: F401


def activate(api: UserApi) -> None:
    starter.activate(api)

    # A Plugin's Settings have their defaults until set here; a bundled Plugin you don't want is disabled.
    # api.enable(EvilPlugin, escape_keys="jj")
    # api.disable(BufferlinePlugin)

    # Keys: a later bind replaces the starter's at the same keys, and unbind removes one.
    # api.in_group(LEADER).bind(KeyBind("w", buffer_save))  # M-m w
    # api.in_group(FILE).unbind("s")  # M-m f s
    # api.in_scope(NORMAL).keymap.bind(KeyBind("SPC", LEADER))  # SPC is the leader too, in normal state

    # Let agents started from kelpye see and control every tab of your running Chrome, signed in
    # as you, without kelpye asking or logging. browser-show says what is still missing.
    # api.enable(BrowserPlugin, mcp=True, default="chrome")  # or "system", when Chrome is the default

    # Language servers: uncomment a line to start that server for Buffers of its type. Each is a
    # program you install yourself (kelpye never downloads one); in a Workspace you haven't
    # trusted, kelpye asks before starting it. TYPESCRIPT and JAVASCRIPT cover tsx and jsx.
    # api.in_scope(PYTHON).values.set(LANGUAGE_SERVERS, ("pyright", "ruff"))
    # api.in_scope(GO).values.set(LANGUAGE_SERVERS, ("gopls",))
    # api.in_scope(RUST).values.set(LANGUAGE_SERVERS, ("rust-analyzer",))
    # api.in_scope(C).values.set(LANGUAGE_SERVERS, ("clangd",))
    # api.in_scope(CPP).values.set(LANGUAGE_SERVERS, ("clangd",))
    # api.in_scope(TYPESCRIPT).values.set(LANGUAGE_SERVERS, ("typescript-language-server",))
    # api.in_scope(JAVASCRIPT).values.set(LANGUAGE_SERVERS, ("typescript-language-server",))
    # api.in_scope(PROTO).values.set(LANGUAGE_SERVERS, ("buf",))

    # The coding agents M-m a n opens: programs you install and log in to yourself. With more than one,
    # api.enable(AssistantPlugin, default_harness="claude") picks which. ClaudeCode and Codex are handed
    # kelpye's tools; any other command runs too, without them.
    # api.values.set(HARNESSES, {
    #     "claude": ClaudeCode(),
    #     "codex": Codex(),
    #     "other": Harness(("some-cli",)),
    # })

    # Docks: Agent Sessions and Walkthrough outlines open in the right dock, everything
    # else in the main area (ui.region at each Buffer Type); the default terminal (M-m o T) and
    # the Python Console (M-m o r) move to the bottom dock while the main area shows text. C-w d (M-m v d)
    # toggles, focuses and moves between them. Sizes are Cells, drawn at most 40% of the window.
    # api.in_scope(HARNESS).values.set(REGION, Region.LEFT)
    # api.values.set(DOCK_RIGHT_SIZE, 100)

    # What Agent Sessions may do (findandpick picker=agent-permissions lists it): the starter allows
    # what each Plugin offers, and anything no rule names asks you. Change a rule here.
    # api.values.update(AGENT_PERMISSIONS, {buffer_save: "allow"})

    # A Plugin the starter doesn't enable (pip-installed, or your own): nothing of its is bound or
    # allowed until these lines say so.
    # api.enable(MyPlugin)
    # api.bind_keys(MyPlugin)
    # api.values.update(AGENT_PERMISSIONS, MyPlugin.agent_permissions)
