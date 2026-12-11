"""Internal tmux pane entry point, executed by absolute path with Python -I.

The one-use spawn environment is not retained in tmux's saved argv: a bare
manual respawn must not rerun a team launch.
"""

import base64
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

OWNER = "@workmux_team_owner"
LEADER = "@workmux_team_leader"
START = "@workmux_team_start"
EXPECTED = "@workmux_team_expected_launch"
REGISTRATION = "@workmux_team_registration"
MOUNTS = "@workmux_team_mounts"
SPAWN = "WORKMUX_TEAM_SPAWN"
REFUSED = 125


def process_details(pid: int) -> tuple[int, str, int, int] | None:
    """Return start time, state, parent PID and terminal session ID."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
    except (ProcessLookupError, FileNotFoundError):
        return None
    return int(fields[19]), fields[0].decode("ascii"), int(fields[1]), int(fields[3])


def process_stat(pid: int) -> tuple[int, str] | None:
    details = process_details(pid)
    return details[:2] if details is not None else None


def _launch(payload: str) -> int:
    executable, profile, directory, path, command, pi_args = json.loads(base64.urlsafe_b64decode(payload))
    try:
        os.chdir(directory)
        os.environ["PATH"] = path
        os.environ.pop("WORKMUX_TEAM_PROFILE", None)
        if profile is None:
            argv = [executable, *pi_args]
        else:
            os.environ["WORKMUX_TEAM_PROFILE"] = profile
            argv = [executable, "-c", command]
            if pi_args:
                # Preserve sh -c's default $0, so Pi arguments start at $1.
                argv.extend((executable, *pi_args))
        os.execv(argv[0], argv)
    except OSError as error:
        print(f"workmux: {error}", file=sys.stderr)
        return 126


def main() -> int:
    token, executable, window, operation, *args = sys.argv[1:]
    if os.environ.pop(SPAWN, None) != token:
        return REFUSED
    pane = os.environ.get("TMUX_PANE", "")
    if not re.fullmatch(r"%[0-9]+", pane):
        return REFUSED
    pid = os.getpid()
    identity = process_stat(pid)
    # Plain creation is portable. Linux ownership is recorded when available;
    # only reset/profile creation require /proc and pidfds.
    if identity is None and operation != "pi":
        return REFUSED
    start = str(identity[0]) if identity else ""
    guard = (f"#{{&&:#{{==:#{{window_id}},{window}}},"
             f"#{{&&:#{{==:#{{{OWNER}}},{token}}},"
             f"#{{&&:#{{==:#{{{LEADER}}},{pid}}},#{{==:#{{pane_pid}},{pid}}}}}}}}}")
    command = f"set-option -p -t {pane} {START} '{start}' ; display-message -p owned"
    socket = os.environ["TMUX"].rsplit(",", 2)[0]
    # An initial split has to tell the parent its new pane ID before it can
    # stamp the leader. A respawn and its stamp are already in one tmux queue.
    deadline = time.monotonic() + 5
    while True:
        result = subprocess.run([executable, "-S", socket, "-N", "if-shell", "-F", "-t", pane,
                                 guard, command], stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, timeout=3)
        if result.stdout.strip() == "owned":
            break
        if operation != "reserve" or result.returncode or time.monotonic() >= deadline:
            return REFUSED
        time.sleep(0.03)
    if operation == "reserve":
        # Hold the pane open without consuming any terminal input.
        while True:
            signal.pause()
    if operation == "park":
        return 0
    return _launch(args[0])


if __name__ == "__main__":
    raise SystemExit(main())
