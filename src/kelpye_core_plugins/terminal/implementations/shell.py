"""Which program a terminal runs, its environment, and shell integration.

Shell integration: bash, zsh and fish start through wrapper startup files
that load the user's own first, then report prompts (OSC 133 A as one
starts; bash and zsh add B to the end of ``PS1``, so it is known when the
line editor is reading), commands (OSC 633 E then OSC 133 C), exit codes
(OSC 133 D) and the working directory (OSC 7). The user's dotfiles are
never edited.

The wrappers are written to the shell's own Host through the Host interface
only (``~/.cache/kelpye/shell-integration``, the files 0600), so they work
on a remote Host as on this one. Every shell started later sources them,
so they must stay the user's alone: each directory from ``~/.cache/kelpye``
down is made exactly 0700, which fails unless the user owns it. Once a
parent is the user's and 0700, nobody else can change what is in it, so
anything found there that isn't what kelpye would have made (a symlink in
place of a directory or a wrapper file) is refused rather than followed.
``~/.cache/kelpye`` itself may be a symlink the user made. Nothing user-controlled is put into shell code: the
wrapper's location reaches each shell as an argv element (bash's
``--init-file``) or an environment variable (``ZDOTDIR``,
``KELPYE_SHELL_INTEGRATION``), never spliced into a script.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from kelpye.interfaces.hosts.host import FileKind, Host

DIRECTORY = PurePosixPath(".cache/kelpye/shell-integration/v1")  # under the Host's home
PROBE_BYTES = 8192  # the most output the login-shell probe may give

# Reports $SHELL and whether and how ZDOTDIR is set, NUL-separated. Fixed text: nothing is interpolated.
_PROBE = 'printf "%s\\0%s\\0%s" "${SHELL-}" "${ZDOTDIR+set}" "${ZDOTDIR-}"'

BASH = r"""# kelpye shell integration for bash: loads your startup files, then reports
# prompts, commands, exit codes and the directory to the terminal.
if [ -n "${KELPYE_LOGIN-}" ]; then
  unset KELPYE_LOGIN
  [ -r /etc/profile ] && . /etc/profile
  for __kelpye_f in ~/.bash_profile ~/.bash_login ~/.profile; do
    if [ -r "$__kelpye_f" ]; then . "$__kelpye_f"; break; fi
  done
  unset __kelpye_f
else
  [ -r /etc/bash.bashrc ] && . /etc/bash.bashrc
  [ -r ~/.bashrc ] && . ~/.bashrc
fi
unset KELPYE_SHELL_INTEGRATION

if [[ $- == *i* && -z "${__kelpye_loaded-}" ]]; then
  __kelpye_loaded=1
  __kelpye_esc() {
    local s=$1
    s=${s//\\/\\\\}; s=${s//;/\\x3b}; s=${s//$'\n'/\\x0a}; s=${s//$'\r'/\\x0d}
    s=${s//$'\e'/\\x1b}; s=${s//$'\a'/\\x07}; s=${s//$'\x18'/\\x18}; s=${s//$'\x1a'/\\x1a}
    REPLY=$s
  }
  __kelpye_status() {
    __kelpye_s=$?
    if [ "${__kelpye_state-}" = running ]; then builtin printf '\033]133;D;%s\007' "$__kelpye_s"; fi
    __kelpye_state=
    return "$__kelpye_s"
  }
  __kelpye_ready() {
    local LC_ALL=C s=$PWD out= c i
    for (( i = 0; i < ${#s}; i++ )); do
      c=${s:i:1}
      case $c in
        [a-zA-Z0-9/._~-]) out+=$c ;;
        *) builtin printf -v c '%%%02X' "'$c"; out+=$c ;;
      esac
    done
    builtin printf '\033]7;file://%s\007\033]133;A\007' "$out"
    [[ $PS1 == *'133;B'* ]] || PS1=$PS1'\[\033]133;B\007\]'
    __kelpye_state=prompt
  }
  __kelpye_debug() {
    [ "${__kelpye_state-}" = prompt ] || return 0
    [ -n "${COMP_LINE-}" ] && return 0
    __kelpye_state=running
    local h
    h=$(HISTTIMEFORMAT= builtin history 1)
    [[ $h =~ ^[[:space:]]*[0-9]+[*]?[[:space:]]+(.*)$ ]] && h=${BASH_REMATCH[1]}
    __kelpye_esc "$h"
    builtin printf '\033]633;E;%s\007\033]133;C\007' "$REPLY"
  }
  if [[ "$(declare -p PROMPT_COMMAND 2>/dev/null)" == "declare -a"* ]]; then
    PROMPT_COMMAND=(__kelpye_status "${PROMPT_COMMAND[@]}" __kelpye_ready)
  else
    PROMPT_COMMAND=$'__kelpye_status\n'"${PROMPT_COMMAND-}"$'\n__kelpye_ready'
  fi
  __kelpye_trap=$(trap -p DEBUG)
  if [ -n "$__kelpye_trap" ]; then
    eval "set -- $__kelpye_trap"
    trap "__kelpye_debug; $3" DEBUG
    set --
  else
    trap __kelpye_debug DEBUG
  fi
  unset __kelpye_trap
fi
"""

ZSHENV = r"""# kelpye shell integration for zsh: puts ZDOTDIR back, loads your .zshenv
# (zsh then loads the rest of your startup files), then adds the hooks.
if [[ -n "${KELPYE_ZDOTDIR+x}" ]]; then
  ZDOTDIR=$KELPYE_ZDOTDIR
  unset KELPYE_ZDOTDIR
else
  unset ZDOTDIR
fi
if [[ -r "${ZDOTDIR:-$HOME}/.zshenv" ]]; then
  builtin source "${ZDOTDIR:-$HOME}/.zshenv"
fi
if [[ -o interactive && -n "${KELPYE_SHELL_INTEGRATION-}" ]]; then
  builtin source "$KELPYE_SHELL_INTEGRATION/kelpye.zsh"
fi
unset KELPYE_SHELL_INTEGRATION
"""

ZSH = r"""# kelpye shell integration for zsh: reports prompts, commands, exit codes
# and the directory to the terminal.
typeset -g __kelpye_running=
__kelpye_esc() {
  local s=$1
  s=${s//\\/\\\\}; s=${s//;/\\x3b}; s=${s//$'\n'/\\x0a}; s=${s//$'\r'/\\x0d}
  s=${s//$'\e'/\\x1b}; s=${s//$'\a'/\\x07}; s=${s//$'\x18'/\\x18}; s=${s//$'\x1a'/\\x1a}
  REPLY=$s
}
__kelpye_precmd() {
  local s=$?
  if [[ -n $__kelpye_running ]]; then
    builtin printf '\033]133;D;%s\007' "$s"
    __kelpye_running=
  fi
  local LC_ALL=C out= c i
  for (( i = 1; i <= ${#PWD}; i++ )); do
    c=${PWD[i]}
    case $c in
      ([a-zA-Z0-9/._~-]) out+=$c ;;
      (*) builtin printf -v c '%%%02X' "'$c"; out+=$c ;;
    esac
  done
  builtin printf '\033]7;file://%s\007\033]133;A\007' "$out"
  [[ $PS1 == *'133;B'* ]] || PS1=$PS1$'%{\e]133;B\a%}'
}
__kelpye_preexec() {
  __kelpye_running=1
  __kelpye_esc "$1"
  builtin printf '\033]633;E;%s\007\033]133;C\007' "$REPLY"
}
autoload -Uz add-zsh-hook
add-zsh-hook precmd __kelpye_precmd
add-zsh-hook preexec __kelpye_preexec
"""

FISH = r"""# kelpye shell integration for fish: reports prompts, commands, exit codes
# and the directory to the terminal. Run by fish -C, after your config.
set -e KELPYE_SHELL_INTEGRATION
if status is-interactive
    function __kelpye_preexec --on-event fish_preexec
        set -g __kelpye_running 1
        set -l e (string escape --style=url -- $argv[1] | string replace -ra -- '%([0-7][0-9A-Fa-f])' '\\\\x$1')
        set e (string unescape --style=url -- $e)
        printf '\e]633;E;%s\a\e]133;C\a' "$e"
    end
    function __kelpye_postexec --on-event fish_postexec
        set -l s $status
        if set -q __kelpye_running
            printf '\e]133;D;%s\a' $s
            set -e __kelpye_running
        end
    end
    function __kelpye_prompt --on-event fish_prompt
        printf '\e]7;file://%s\a\e]133;A\a' (string escape --style=url -- $PWD)
    end
end
"""

FILES: Mapping[str, str] = {"kelpye.bash": BASH, "zsh/.zshenv": ZSHENV, "kelpye.zsh": ZSH, "kelpye.fish": FISH}
SHELLS = frozenset({"bash", "zsh", "fish"})


@dataclass(frozen=True, slots=True)
class LoginShell:
    """What the probe found on a Host: its user's shell, and ZDOTDIR if set."""

    path: str
    zdotdir: str | None


async def probe(host: Host) -> LoginShell:
    """The Host user's ``$SHELL`` (``/bin/sh`` when unset or not an absolute
    path) and ``ZDOTDIR``, asked of ``/bin/sh`` on the Host."""
    proc = await host.spawn(["/bin/sh", "-c", _PROBE])
    out = bytearray()
    try:
        await proc.close_stdin()
        async for chunk in proc.stdout():
            out += chunk
            if len(out) > PROBE_BYTES:
                break
    finally:
        await proc.kill()
    shell, is_set, zdotdir = (bytes(out).decode("utf-8", "replace").split("\0") + ["", "", ""])[:3]
    if not shell.startswith("/") or "\n" in shell:
        shell = "/bin/sh"
    return LoginShell(shell, zdotdir if is_set == "set" else None)


async def install(host: Host) -> PurePosixPath:
    """Write the wrapper files to ``host`` and return their directory.
    Raises ValueError if a directory or file on the way is a symlink or the
    wrong kind, and OSError (PermissionError) if a directory isn't the user's."""
    base = host.home / DIRECTORY
    top = len(host.home.parts) + 2  # ~/.cache/kelpye
    for depth in range(top, len(base.parts) + 1):
        await _private_dir(host, PurePosixPath(*base.parts[:depth]), follow=depth == top)
    await _private_dir(host, base / "zsh", follow=False)
    for directory in (base, base / "zsh"):
        names = {PurePosixPath(n).name for n in FILES if (base / n).parent == directory}
        for entry in await host.list_dir(directory):
            if entry.name in names and entry.stat.kind is not FileKind.FILE:
                raise ValueError(f"{directory / entry.name} isn't a regular file")
    for name, text in FILES.items():
        await host.write(base / name, text.encode(), expect=None, mode=0o600)
    return base


async def _private_dir(host: Host, path: PurePosixPath, *, follow: bool) -> None:
    """``path`` made a directory with mode exactly 0700. Unless ``follow``,
    an existing ``path`` that is a symlink (or not a directory) is refused
    first; its parent is private, so that can't change meanwhile."""
    if not follow:
        entry = next((e for e in await host.list_dir(path.parent) if e.name == path.name), None)
        if entry is not None and entry.stat.kind is not FileKind.DIRECTORY:
            raise ValueError(f"{path} isn't a directory of its own")
    await host.mkdir(path, mode=0o700)


type Wrapped = tuple[tuple[str, ...], Mapping[str, str], bool]
"""An argv, its environment, and whether the shell will report through shell integration."""


def shell_kind(argv: Sequence[str]) -> str | None:
    """``bash``, ``zsh`` or ``fish`` for a bare shell (no arguments), else None."""
    if len(argv) != 1:
        return None
    name = PurePosixPath(argv[0]).name
    return name if name in SHELLS else None


def wrapped(
    configured: Sequence[str], login: LoginShell | None, env: Mapping[str, str], integration: PurePosixPath | None
) -> Wrapped:
    """The argv and environment for a terminal. ``configured`` is
    ``terminal.shell`` (empty: ``login``'s shell, started as a login shell).
    ``env`` is the environment so far; ``integration`` the wrappers'
    directory, None when shell integration is off or couldn't be installed.
    Only a bare bash, zsh or fish is wrapped: arguments are the user's to
    choose."""
    as_login = not configured
    argv: tuple[str, ...] = tuple(configured) if configured else (login.path if login else "/bin/sh",)
    kind = shell_kind(argv)
    out = dict(env)
    if integration is None or kind is None:
        return (*argv, "-l") if as_login else argv, out, False
    out["KELPYE_SHELL_INTEGRATION"] = str(integration)
    if kind == "bash":
        if as_login:
            out["KELPYE_LOGIN"] = "1"
        return (argv[0], "--init-file", str(integration / "kelpye.bash"), "-i"), out, True
    if kind == "zsh":
        original = env.get("ZDOTDIR") if "ZDOTDIR" in env else (login.zdotdir if login else None)
        if original is not None:
            out["KELPYE_ZDOTDIR"] = original
        out["ZDOTDIR"] = str(integration / "zsh")
        return (*argv, "-l") if as_login else argv, out, True
    fish = (argv[0], "-C", "source $KELPYE_SHELL_INTEGRATION/kelpye.fish")
    return (argv[0], "-l", *fish[1:]) if as_login else fish, out, True


def quote(text: str) -> str:
    """``text`` as one word for bash, zsh and fish alike: quotes and backslashes,
    which fish reads differently inside quotes, are escaped outside them."""
    return "'" + "".join(f"'\\{c}'" if c in "\\'" else c for c in text) + "'"
