"""Built-in Linux worker launcher: opt-in filesystem guardrails, not isolation."""

from contextlib import suppress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import NoReturn

from .core import Tmux, WorkmuxError, quote_tmux
from .team_worker import EXPECTED, LEADER, MOUNTS


def _mount_path(value: str) -> Path:
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as error:
        raise WorkmuxError(f"Cannot use mount path {value!r}: {error}") from error
    if path == Path("/") or not (path.is_file() or path.is_dir()):
        raise WorkmuxError(f"A mount path must be a regular file or a directory other than '/': {value!r}")
    return path


def _plan(read_only: list[str], read_write: list[str], pi_options: list[str], env: dict[str, str]
          ) -> tuple[list[str], dict[str, list[str]]]:
    if sys.platform != "linux":
        raise WorkmuxError("The bwrap team launcher requires Linux.")
    path = env.get("PATH", os.defpath)
    bwrap = shutil.which("bwrap", path=path)
    if bwrap is None:
        raise WorkmuxError("bwrap was not found on PATH. Install Bubblewrap.")
    pi = shutil.which("pi", path=path)
    if pi is None:
        raise WorkmuxError("pi was not found on PATH.")
    ro = {_mount_path(value) for value in read_only}
    rw = {_mount_path(value) for value in read_write}
    if conflicts := ro & rw:
        raise WorkmuxError(f"Paths cannot be both read-only and writable: {', '.join(map(str, sorted(conflicts)))}")

    # Keep the host filesystem (including devices), environment, PIDs, network,
    # and controlling terminal. Only explicit mounts change the file write policy.
    args = [os.path.abspath(bwrap), "--unshare-user", "--die-with-parent", "--dev-bind", "/", "/"]
    mounts: dict[str, list[str]] = {}
    for mount in sorted(ro | rw, key=lambda value: (len(value.parts), value)):
        # Parent first so a more specific path can override its parent.
        mode, flag = ("read-only", "--ro-bind") if mount in ro else ("read-write", "--dev-bind")
        args.extend((flag, str(mount), str(mount)))
        mounts.setdefault(mode, []).append(str(mount))
    return [*args, "--", os.path.abspath(pi), *pi_options], mounts


def _report(mounts: dict[str, list[str]], env: dict[str, str]) -> None:
    pane = env.get("TMUX_PANE", "")
    tmux = re.fullmatch(r"(/.+),[0-9]+,[0-9]+", env.get("TMUX", ""))
    if not mounts or not tmux or not re.fullmatch(r"%[0-9]+", pane):
        return
    with suppress(OSError, WorkmuxError, subprocess.TimeoutExpired):
        if os.tcgetpgrp(0) != os.getpgrp():
            return
        tty = os.ttyname(0)
        if not re.fullmatch(r"/dev/pts/[0-9]+", tty):
            return
        leader = os.getsid(0)
        guard = f"#{{&&:#{{==:#{{pane_tty}},{tty}}},#{{==:#{{pane_pid}},{leader}}}}}"
        if env.get("WORKMUX_TEAM_ROLE") == "lead":
            guard = f"#{{&&:{guard},#{{==:#{{{LEADER}}},{leader}}}}}"
        if launch := env.get("WORKMUX_TEAM_LAUNCH_ID"):
            if not re.fullmatch(r"[0-9a-f]{32}", launch):
                return
            guard = f"#{{&&:{guard},#{{==:#{{{EXPECTED}}},{launch}}}}}"
        value = quote_tmux(json.dumps(mounts))
        Tmux(socket=tmux[1], start_server=False, timeout=2).run(
            "if-shell", "-F", "-t", pane, guard, f"set-option -p -t {pane} {MOUNTS} {value}")


def launch_bwrap(read_only: list[str], read_write: list[str], pi_options: list[str] | None = None) -> NoReturn:
    """Run Pi with the host filesystem and any requested mount overrides."""
    env = dict(os.environ)
    args, mounts = _plan(read_only, read_write, pi_options or [], env)
    _report(mounts, env)
    try:
        os.execv(args[0], args)
    except OSError as error:
        raise WorkmuxError(f"Could not execute Bubblewrap: {error}") from error
