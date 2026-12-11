"""Core interfaces. Plugins may import only from here; the user's own
``init.py`` may import anything (ADR 0006). ``core_settings`` holds the
Settings the core itself declares.

- ``text``: text, Selections, Buffers, decorations
- ``ui``: Views, Embeds, keys, prompts, styles, the Client contract
- ``hosts``: Locations, Hosts, Workspaces
- ``config``: Scopes and Settings
- ``runtime``: Commands, Events, Extensions, the Plugin API
"""
