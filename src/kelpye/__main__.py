"""``kelpye-core`` (``python -m kelpye``): run a headless core.

``kelpye-core serve [--socket PATH] [--config-dir DIR | --no-init] [--exit-with-last-client]``
``kelpye-core mcp [--socket PATH]``

Serves a core on the user-only Unix socket (``client.serve``) until it is
asked to exit: by ``kelpye-exit``, by closing the last window when started
with ``--exit-with-last-client``, or by SIGTERM or SIGINT, which exit at
once without asking about modified Buffers. Started with
``--exit-with-last-client``, the core also exits if no Client attaches
within ``START_GRACE_SECONDS``, so a desktop Client that failed at start
doesn't leave a core behind.

``mcp`` runs the MCP Bridge on stdin and stdout for an agent host (needs
the ``mcp`` extra). It exits when stdin closes, or with a message on stderr
when the attach is refused or the Agent Session ends. A launch token in
``KELPYE_AGENT_TOKEN`` (hex, ``ui/agent.py`` ``TOKEN_ENV``) is removed from
its environment at once, so nothing it starts inherits it, and sent to bind.

Logs go to stderr, every line made safe (``textsafe.sanitize``), so a file
name can't put terminal escapes into a log someone reads with ``cat``.

Exit status: 0 after a requested exit, 1 on an error, 2 for bad arguments,
3 when another core is already serving at the socket. ``mcp`` exits 1 when
the attach is refused or the session ends with an error.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import logging
import os
import signal
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from kelpye.implementations.textsafe import sanitize

if TYPE_CHECKING:
    from kelpye.implementations.core.core import Core

START_GRACE_SECONDS = 30.0
ALREADY_SERVING = 3

log = logging.getLogger("kelpye.serve")


class SafeFormatter(logging.Formatter):
    """Formats as usual, then shows unsafe characters visibly, line by line."""

    def format(self, record: logging.LogRecord) -> str:
        return "\n".join(sanitize(line) for line in super().format(record).split("\n"))


def default_config_dir() -> Path:
    """``$XDG_CONFIG_HOME/kelpye``, or ``~/.config/kelpye``."""
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base and Path(base).is_absolute() else Path.home() / ".config"
    return root / "kelpye"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kelpye-core", description="Run a headless kelpye core.")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="serve a core on a Unix socket")
    serve.add_argument("--socket", type=Path, help="the socket (default: $XDG_RUNTIME_DIR/kelpye/core.sock)")
    config = serve.add_mutually_exclusive_group()
    config.add_argument("--config-dir", type=Path, help="where init.py is (default: $XDG_CONFIG_HOME/kelpye)")
    config.add_argument("--no-init", action="store_true", help="skip init.py and run the starter configuration")
    serve.add_argument("--exit-with-last-client", action="store_true",
                       help="exit when the last window closes, or if none attaches at start")
    serve.add_argument("--start-grace", type=float, default=START_GRACE_SECONDS, help=argparse.SUPPRESS)
    mcp = commands.add_parser("mcp", help="run the MCP Bridge on stdio for an agent host")
    mcp.add_argument("--socket", type=Path, help="the core's socket (default: $XDG_RUNTIME_DIR/kelpye/core.sock)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(SafeFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    if args.command == "mcp":
        return _mcp(args)
    try:
        return asyncio.run(_serve(args))
    except FileExistsError as e:
        log.error("%s", e)
        return ALREADY_SERVING
    except (OSError, ValueError) as e:
        log.error("can't serve: %s", e)
        return 1


async def _serve(args: argparse.Namespace) -> int:
    from kelpye.implementations.core.core import start_core
    from kelpye.interfaces.ui.agent import TOKEN_ENV
    from kelpye.interfaces.ui.client import default_socket, default_state_dir, serve
    from kelpye.interfaces.ui.visit import SOCKET_ENV, TERMINAL_ENV

    config_dir = None if args.no_init else (args.config_dir or default_config_dir())
    socket = (args.socket or default_socket()).absolute()
    core = await start_core(config_dir=config_dir, state_dir=default_state_dir(),
                            exit_with_last_client=args.exit_with_last_client)
    try:
        server = await serve(core, socket)
        # Like tmux's $TMUX: every local process the core starts, terminals
        # included, can reach it (ui/visit.py). A terminal this core was
        # started from isn't one of its own.
        os.environ[SOCKET_ENV] = str(server.socket)
        os.environ.pop(TERMINAL_ENV, None)
        os.environ.pop(TOKEN_ENV, None)  # started from an agent's terminal: that Agent Session isn't this core's
        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, _stop, core, sig)
            log.info("serving at %s (pid %d)", server.socket, os.getpid())
            if args.exit_with_last_client:
                loop.call_later(args.start_grace, _exit_if_unused, core)
            await core.exit_requested.wait()
            log.info("exiting")
        finally:
            await server.close()
    finally:
        await core.close()
    return 0


def take_token() -> bytes | None:
    """Pop the launch token from the environment. Raises ValueError for one
    that isn't ``TOKEN_BYTES`` in hex."""
    from kelpye.interfaces.ui.agent import TOKEN_BYTES, TOKEN_ENV

    raw = os.environ.pop(TOKEN_ENV, None)
    if raw is None:
        return None
    try:
        token = bytes.fromhex(raw)
    except ValueError:
        token = b""
    if len(token) != TOKEN_BYTES:
        raise ValueError(f"{TOKEN_ENV} isn't a launch token")
    return token


def _mcp(args: argparse.Namespace) -> int:
    log = logging.getLogger("kelpye.mcp")
    try:
        token = take_token()
    except ValueError as e:
        log.error("%s", e)
        return 1
    if importlib.util.find_spec("mcp") is None:
        print("kelpye-core mcp: install kelpye[mcp]", file=sys.stderr)
        return 1
    from kelpye.implementations.mcp.bridge import serve_stdio
    from kelpye.interfaces.ui.client import default_socket
    from kelpye.interfaces.ui.visit import SOCKET_ENV

    # The kelpye whose terminal this runs in, else the default one.
    inherited = os.environ.get(SOCKET_ENV)
    socket = args.socket or (Path(inherited) if inherited else default_socket())
    ended = asyncio.run(serve_stdio(socket.absolute(), token))
    if ended is None:
        return 0
    (log.error if ended.error else log.info)("%s", ended.reason)
    return 1 if ended.error else 0


def _stop(core: Core, sig: signal.Signals) -> None:
    log.warning("stopping on %s; modified Buffers aren't saved", sig.name)
    core.request_exit("the core was stopped")


def _exit_if_unused(core: Core) -> None:
    if not core.clients.all():
        log.info("no Client attached within the start grace; exiting")
        core.request_exit("no Client attached")


if __name__ == "__main__":
    sys.exit(main())
