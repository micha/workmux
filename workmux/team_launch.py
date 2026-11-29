"""Built-in Linux worker launcher: a filesystem guardrail, not a security boundary."""

from contextlib import suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
from typing import NoReturn
from uuid import uuid4

from .core import TMUX_EXECUTABLE, Tmux, WorkmuxError, quote_tmux
from .team_worker import EXPECTED, LEADER


WRITABLE = "@workmux_team_writable"
_SYSTEM = tuple(map(Path, ("/usr", "/etc", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32",
                           "/nix/store")))
_PSEUDO = tuple(map(Path, ("/dev", "/proc", "/sys")))
_SHARED_TOP = set(map(Path, ("/tmp", "/var", "/var/tmp", "/run", "/nix", "/home", "/root")))
_XDG_DIRS = ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")


@dataclass(frozen=True)
class _Plan:
    argv: list[str]
    writable: list[str]
    socket: str | None
    peloton: Path


def _path(value: str, *, label: str) -> Path:
    try:
        return Path(value).expanduser().resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as error:
        raise WorkmuxError(f"Cannot use {label} path {value!r}: {error}") from error


def _existing(value: str | Path) -> Path | None:
    try:
        return Path(value).resolve(strict=True)
    except (OSError, ValueError, RuntimeError):
        return None


def _broad(path: Path, home: Path) -> bool:
    return home.is_relative_to(path) or path in _SHARED_TOP


def _grant(value: str, *, home: Path, write: bool) -> Path:
    kind = "writable" if write else "read-only"
    path = _path(value, label=kind)
    if (_broad(path, home) or any(path.is_relative_to(root) for root in _PSEUDO)
            or (write and any(path.is_relative_to(root.resolve()) for root in _SYSTEM))):
        raise WorkmuxError(f"Refusing a broad or system {kind} mount: {str(path)!r}")
    if not (path.is_file() or path.is_dir()):
        raise WorkmuxError(f"A {kind} mount must be a regular file or directory: {str(path)!r}")
    return path


def _peloton(home: Path, env: dict[str, str]) -> tuple[Path, Path | None]:
    runtime = env.get("XDG_RUNTIME_DIR")
    if runtime:
        if not os.path.isabs(runtime):
            raise WorkmuxError("XDG_RUNTIME_DIR must be absolute for the bwrap launcher.")
        parent = _path(runtime, label="XDG runtime")
        if (parent == Path("/") or parent in _SHARED_TOP or not parent.is_dir()
                or any(parent.is_relative_to(root.resolve()) for root in (*_SYSTEM, *_PSEUDO))):
            raise WorkmuxError(f"Invalid XDG runtime directory: {str(parent)!r}")
        directory = parent / "pi-peloton"
    else:
        parent = None
        directory = home / ".pi" / "peloton-runtime"
        # A symlinked ~/.pi must not redirect creation of host files elsewhere.
        if directory.parent.is_symlink():
            raise WorkmuxError("Set XDG_RUNTIME_DIR to share Peloton when ~/.pi is symlinked.")
    return directory, parent


def _private(directory: Path) -> bool:
    identity = directory.lstat()
    return stat.S_ISDIR(identity.st_mode) and identity.st_uid == os.getuid() and not identity.st_mode & 0o077


def _prepare_peloton(directory: Path) -> None:
    try:
        directory.parent.mkdir(mode=0o700, exist_ok=True)
        directory.mkdir(mode=0o700, exist_ok=True)
        if not _private(directory):
            raise WorkmuxError(f"Peloton socket directory must be private and owned by you: {str(directory)!r}")
    except OSError as error:
        raise WorkmuxError(f"Cannot prepare Peloton socket directory {str(directory)!r}: {error}") from error


def _check_bwrap(executable: str) -> None:
    try:
        result = subprocess.run([executable, "--version"], stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, check=True, timeout=2)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise WorkmuxError(f"Could not check Bubblewrap version: {error}") from error
    version = re.match(r"bubblewrap (\d+)\.(\d+)", result.stdout)
    if version is None or tuple(map(int, version.groups())) < (0, 11):
        raise WorkmuxError("The bwrap team launcher requires Bubblewrap 0.11 or newer.")


def _executable(name: str, env: dict[str, str]) -> Path | None:
    found = shutil.which(name, path=env.get("PATH", os.defpath))
    return _existing(found) if found else None


def _plan(read_only: list[str], read_write: list[str], pi_options: list[str], env: dict[str, str]) -> _Plan:
    if sys.platform != "linux":
        raise WorkmuxError("The bwrap team launcher requires Linux.")
    bwrap = _executable("bwrap", env)
    if bwrap is None:
        raise WorkmuxError("bwrap was not found on PATH. Install Bubblewrap 0.11 or newer.")
    pi = _executable("pi", env)
    if pi is None:
        raise WorkmuxError("pi was not found on PATH.")
    home = _path(env.get("HOME") or str(Path.home()), label="home")
    project = _grant(os.getcwd(), home=home, write=False)
    rw = {_grant(path, home=home, write=True) for path in read_write}
    ro = {_grant(path, home=home, write=False) for path in read_only}
    if conflicts := rw & ro:
        raise WorkmuxError(f"Paths cannot be both read-only and writable: {', '.join(map(str, sorted(conflicts)))}")
    if project not in rw:
        ro.add(project)

    # Deliberately retain host PIDs, networking, and the controlling terminal.
    args = [str(bwrap), "--unshare-user", "--die-with-parent", "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp"]
    mounts: dict[Path, str] = {}
    for system in _SYSTEM:
        if target := _existing(system):
            mounts[target] = "--ro-bind"
            if system.is_symlink():
                args.extend(("--symlink", os.readlink(system), str(system)))
    # /etc/resolv.conf often points into /run; don't expose the other runtime sockets.
    if resolv := _existing("/etc/resolv.conf"):
        mounts[resolv] = "--ro-bind"

    def add_read(path: Path) -> None:
        # Automatic tool/resource mounts never carve read-only holes in a grant.
        if not any(path.is_relative_to(root) for root in (*rw, *ro, *mounts, *_PSEUDO)):
            mounts[path] = "--ro-bind"

    git_config = home / ".gitconfig"
    if not git_config.is_symlink() and git_config.is_file():
        add_read(git_config)

    path_dirs = []
    for field in env.get("PATH", os.defpath).split(os.pathsep):
        directory = _existing(field)
        if (directory and directory.is_dir() and not _broad(directory, home)
                and not any(directory.is_relative_to(root) for root in _PSEUDO)):
            path_dirs.append(str(directory))
            add_read(directory)
    for resolved in (pi, _executable(TMUX_EXECUTABLE, env), _executable("workmux", env)):
        if resolved is None:
            continue
        # Preserve common npm and pipx installs whose PATH entry is a symlink.
        package = next((parent for parent in resolved.parents if parent.name == "node_modules"), None)
        venv = resolved.parent.parent
        if (venv / "pyvenv.cfg").is_file() and not _broad(venv, home):
            package = venv
        add_read(package or resolved)
    shell = _existing(env.get("SHELL", "/bin/sh"))
    if shell and shell.is_file():
        add_read(shell)
    else:
        shell = Path("/bin/sh")

    agent = _existing(Path(env.get("PI_CODING_AGENT_DIR") or home / ".pi" / "agent").expanduser())
    if agent and (not agent.is_dir() or _broad(agent, home)
                  or any(agent.is_relative_to(root) for root in _PSEUDO)):
        raise WorkmuxError(f"Invalid Pi agent directory: {str(agent)!r}")
    if agent is None and env.get("PI_CODING_AGENT_DIR"):
        raise WorkmuxError("PI_CODING_AGENT_DIR does not name an existing directory.")
    if agent in rw or agent in ro:
        raise WorkmuxError("The Pi agent directory is reserved for disposable copy-on-write state.")

    peloton, runtime = _peloton(home, env)
    lock = Path("/tmp") / f"workmux-teams-{os.getuid()}"
    if any(grant.is_relative_to(root) for grant in (*rw, *ro) for root in (peloton, lock)):
        raise WorkmuxError("The Peloton and Workmux lock directories are reserved by the bwrap launcher.")
    if env.get("WORKMUX_TEAM_ROLE") == "master":
        # Match the fixed per-UID directory in teams._lock. Keep the lock shared
        # with host invocations of team reset even though /tmp is private.
        try:
            if not _private(lock):
                raise WorkmuxError(f"Not a private team lock directory: {lock}")
        except FileNotFoundError:
            pass
        else:
            mounts[lock] = "--bind"

    tmux = re.fullmatch(r"(/.+),([0-9]+),([0-9]+)", env.get("TMUX", ""))
    socket = None
    settings = {}
    if tmux:
        tmux_path = _path(tmux[1], label="tmux socket")
        if not tmux_path.is_socket():
            raise WorkmuxError(f"TMUX does not name a Unix socket: {str(tmux_path)!r}")
        mounts[tmux_path] = "--ro-bind"
        socket = str(tmux_path)
        settings["TMUX"] = f"{socket},{tmux[2]},{tmux[3]}"
    elif env.get("TMUX"):
        raise WorkmuxError("TMUX does not contain an absolute socket path.")

    mounts.update(dict.fromkeys(rw, "--bind"))
    mounts.update(dict.fromkeys(ro, "--ro-bind"))
    mounts[peloton] = "--bind"
    if agent:
        mounts[agent] = "--tmp-overlay"
    # Parent first so a more-specific grant can override the parent mount.
    for path, mode in sorted(mounts.items(), key=lambda pair: (len(pair[0].parts), pair[0])):
        if mode == "--tmp-overlay":
            # Keep relative resource paths in Pi settings anchored at the host path.
            args.extend(("--overlay-src", str(path), mode, str(path)))
        else:
            args.extend((mode, str(path), str(path)))

    scratch = Path("/tmp") / f"workmux-{uuid4().hex}"
    agent_state = agent or scratch / "agent"
    if agent is None:
        args.extend(("--dir", str(agent_state)))
    for variable in _XDG_DIRS:
        directory = scratch / variable.split("_")[1].lower()
        args.extend(("--dir", str(directory)))
        settings[variable] = str(directory)
    if runtime is not None:
        settings["XDG_RUNTIME_DIR"] = str(runtime)
    settings.update(HOME=str(home), PATH=os.pathsep.join(dict.fromkeys(path_dirs)), PWD=str(project),
                    SHELL=str(shell), TMPDIR="/tmp", TMP="/tmp", TEMP="/tmp",
                    PI_CODING_AGENT_DIR=str(agent_state), PI_CODING_AGENT_SESSION_DIR=str(scratch / "sessions"))
    for variable, value in settings.items():
        args.extend(("--setenv", variable, value))
    args.extend(("--chdir", str(project), "--", str(pi), *pi_options))
    return _Plan(args, [str(path) for path in sorted(rw)], socket, peloton)


def _report(plan: _Plan, env: dict[str, str]) -> None:
    pane = env.get("TMUX_PANE", "")
    if not plan.socket or not re.fullmatch(r"%[0-9]+", pane):
        return
    with suppress(OSError, WorkmuxError, subprocess.TimeoutExpired):
        if os.tcgetpgrp(0) != os.getpgrp():
            return
        tty = os.ttyname(0)
        if not re.fullmatch(r"/dev/pts/[0-9]+", tty):
            return
        leader = os.getsid(0)
        guard = f"#{{&&:#{{==:#{{pane_tty}},{tty}}},#{{==:#{{pane_pid}},{leader}}}}}"
        if env.get("WORKMUX_TEAM_ROLE") == "master":
            guard = f"#{{&&:{guard},#{{==:#{{{LEADER}}},{leader}}}}}"
        if launch := env.get("WORKMUX_TEAM_LAUNCH_ID"):
            if not re.fullmatch(r"[0-9a-f]{32}", launch):
                return
            guard = f"#{{&&:{guard},#{{==:#{{{EXPECTED}}},{launch}}}}}"
        value = quote_tmux(json.dumps(plan.writable))
        Tmux(socket=plan.socket, start_server=False, timeout=2).run(
            "if-shell", "-F", "-t", pane, guard, f"set-option -p -t {pane} {WRITABLE} {value}")


def launch_bwrap(read_only: list[str], read_write: list[str], pi_options: list[str] | None = None) -> NoReturn:
    """Launch Pi in a new mount namespace, using the current cwd as the project."""
    env = dict(os.environ)
    plan = _plan(read_only, read_write, pi_options or [], env)
    _check_bwrap(plan.argv[0])
    _prepare_peloton(plan.peloton)
    _report(plan, env)
    try:
        os.execv(plan.argv[0], plan.argv)
    except OSError as error:
        raise WorkmuxError(f"Could not execute Bubblewrap: {error}") from error
