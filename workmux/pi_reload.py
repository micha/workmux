"""Fixed Pi reload/restart requests over one pane-local tmux mailbox."""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
from typing import Literal
import unicodedata
from uuid import uuid4

from .core import Tmux, WorkmuxError


Action = Literal["reload", "restart"]
_TOKEN = "@workmux-pi-reload-token"
_RESTART_TOKEN = "@workmux-pi-restart-token"
_REQUEST = "@workmux-pi-reload-request"
_RESULT = "@workmux-pi-reload-result"
_ID = r"[0-9a-f]{32}"
_REQUEST_FORMAT = re.compile(rf"{_ID}:{_ID}:([0-9]{{1,16}})(?::restart)?")
_IS_PI = "#{&&:#{!:#{pane_dead}},#{==:#{pane_current_command},pi}}"
_PANE_FORMAT = ("#{pane_id}\t#{s/[\t\r\n]/ /:session_name}\t#{window_index}.#{pane_index}\t"
                + "\t".join("#{" + option + "}" for option in (_TOKEN, _RESTART_TOKEN, _REQUEST)))
_SHARED_RESULTS = {"draft": "Skipped: draft", "busy": "Skipped: busy", "prompt": "Skipped: prompt"}
_RESULTS = {
    "reload": {**_SHARED_RESULTS, "applied": "Applied", "failed": "Reload failed"},
    "restart": {**_SHARED_RESULTS, "restarted": "Applied", "failed": "Restart failed",
                "session": "Skipped: no saved session", "branch": "Skipped: unsafe branch",
                "launch": "Skipped: unsupported launch", "executable": "Skipped: missing executable",
                "preflight": "Restart preflight failed", "mismatch": "Resume mismatch"},
}
_TIMEOUTS = {"reload": 5.0, "restart": 10.0}
_POLL_INTERVAL = 0.05
_MISSING_PANE = ("can't find pane:", "can't find window:", "can't find session:")


def _validate_action(action: str) -> None:
    if action not in _TIMEOUTS:
        raise ValueError("Pi action must be reload or restart")


@dataclass
class _Pane:
    id: str
    token: str
    restart_token: str
    request: str
    locations: set[tuple[str, str]] = field(default_factory=set)
    result: str = ""


def _panes(tmux: Tmux) -> dict[str, _Pane]:
    panes: dict[str, _Pane] = {}
    output = tmux.run("list-panes", "-a", "-f", _IS_PI, "-F", _PANE_FORMAT, missing_ok=True)
    for line in output.split("\n"):
        fields = line.split("\t")
        if len(fields) != 6 or not re.fullmatch(r"%[0-9]+", fields[0]):
            continue
        pane_id, session, index, token, restart_token, request = fields
        pane = panes.setdefault(pane_id, _Pane(pane_id, token, restart_token, request))
        pane.locations.add((re.sub(r"[\x00-\x1f\x7f-\x9f]", "?", session), index))
    return panes


def _advertise(tmux: Tmux, pane: _Pane, request: str, action: Action) -> str:
    # Compare again in tmux's queue: never target a new listener, replace another
    # caller's request, or restart without the same live capability advertisement.
    condition = (f"#{{&&:{_IS_PI},#{{&&:#{{==:#{{{_TOKEN}}},{pane.token}}},"
                 f"#{{==:#{{{_REQUEST}}},{pane.request}}}}}}}")
    if action == "restart":
        condition = f"#{{&&:{condition},#{{==:#{{{_RESTART_TOKEN}}},{pane.token}}}}}"
    try:
        accepted = tmux.run(
            "if-shell", "-F", "-t", pane.id, condition,
            f"set-option -pqu -t {pane.id} {_RESULT} ; "
            f"set-option -p -t {pane.id} {_REQUEST} {request} ; "
            f"wait-for -S workmux-pi-reload-{pane.token} ; display-message -p accepted",
        )
    except WorkmuxError as error:
        if str(error).startswith(_MISSING_PANE):
            return "Pane closed"
        raise
    return "" if accepted == "accepted" else "Handler or request changed"


def _clear(tmux: Tmux, pane: _Pane, request: str) -> None:
    # Best-effort and exact-request guarded. Never clear a newer request/reply or
    # either listener token, including a replacement runtime's advertisement.
    try:
        tmux.run("if-shell", "-F", "-t", pane.id, f"#{{==:#{{{_REQUEST}}},{request}}}",
                 f"set-option -pqu -t {pane.id} {_REQUEST} ; set-option -pqu -t {pane.id} {_RESULT}",
                 missing_ok=True)
    except WorkmuxError:
        pass


def request_panes(tmux: Tmux, action: Action = "reload", *,
                  timeout: float | None = None) -> list[tuple[str, str, str, str]]:
    """Request one fixed operation per pane; only its matching receipt is Applied."""
    _validate_action(action)
    if timeout is None:
        timeout = _TIMEOUTS[action]
    panes = _panes(tmux)
    deadline = time.monotonic() + timeout
    expires = (time.time_ns() // 1_000_000) + int(timeout * 1000)
    pending: dict[str, tuple[_Pane, str, str]] = {}
    try:
        for pane in panes.values():
            pane.result = f"No {action} handler"
            if not re.fullmatch(_ID, pane.token) or (action == "restart" and pane.restart_token != pane.token):
                continue
            previous = _REQUEST_FORMAT.fullmatch(pane.request)
            if pane.request and (not previous or int(previous[1]) > time.time_ns() // 1_000_000 + 60_000):
                pane.result = "Invalid Pi request"
                continue
            if previous and int(previous[1]) > time.time_ns() // 1_000_000:
                pane.result = "Already requested"
                continue
            if time.monotonic() >= deadline:
                pane.result = "Not requested: time limit"
                continue
            request_id = uuid4().hex
            request = f"{pane.token}:{request_id}:{expires}" + (":restart" if action == "restart" else "")
            # Track the attempt before dispatch: tmux may execute the command
            # even if its acknowledgment is lost or the subprocess raises.
            pending[pane.id] = pane, request_id, request
            pane.result = _advertise(tmux, pane, request, action)
            if pane.result:
                del pending[pane.id]
            else:
                pane.result = "No response"
        remaining = set(pending)
        while remaining:
            output = tmux.run("list-panes", "-a", "-F", f"#{{pane_id}}\t#{{{_RESULT}}}", missing_ok=True)
            found = set()
            for line in output.split("\n"):
                pane_id, _, reply = line.partition("\t")
                if pane_id not in remaining:
                    continue
                found.add(pane_id)
                pane, request_id, _ = pending[pane_id]
                reply_id, _, status = reply.partition(":")
                if reply_id == request_id and status in _RESULTS[action]:
                    pane.result = _RESULTS[action][status]
                    remaining.remove(pane_id)
            for pane_id in remaining - found:
                panes[pane_id].result = "Pane closed"
                remaining.remove(pane_id)
            wait = deadline - time.monotonic()
            if wait <= 0 or not remaining:
                break
            time.sleep(min(_POLL_INTERVAL, wait))
    finally:
        for pane, _, request in pending.values():
            _clear(tmux, pane, request)
    rows = []
    for pane in panes.values():
        sessions, indexes = zip(*sorted(pane.locations))
        rows.append((", ".join(sessions), ", ".join(indexes), pane.id, pane.result))
    return sorted(rows)


def _width(text: str) -> int:
    return sum(0 if unicodedata.category(char) in ("Mn", "Me", "Cf") else
               2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in text)


def request_table(tmux: Tmux, action: Action = "reload") -> str:
    rows = request_panes(tmux, action)
    if not rows:
        return "No running Pi panes."
    header = ("Session", "Index", "Pane ID", "Result")
    widths = [max(map(_width, column)) for column in zip(header, *rows)]

    def rule(left, joint, right):
        return left + joint.join("─" * (width + 2) for width in widths) + right

    def row(cells):
        return "│ " + " │ ".join(cell + " " * (width - _width(cell))
                                   for cell, width in zip(cells, widths)) + " │"

    return "\n".join([rule("┌", "┬", "┐"), row(header), rule("├", "┼", "┤"),
                      *map(row, rows), rule("└", "┴", "┘")])


def _popup_client(tmux: Tmux, client: str) -> tuple[int, int, int]:
    info = tmux.run("display-message", "-p", "-c", client,
                    "#{client_name}\t#{client_control_mode}\t#{client_pid}\t#{client_width}\t#{client_height}")
    fields = info.split("\t")
    if (len(fields) != 5 or fields[:2] != [client, "0"] or not client
            or not all(field.isdecimal() for field in fields[2:])):
        raise WorkmuxError(f"Not an attached tmux terminal client: {client!r}")
    return int(fields[2]), int(fields[3]), int(fields[4])


def _popup_size(table: str, width: int, height: int) -> tuple[int, int]:
    lines = table.split("\n")
    # Include the border on each side and one row for less's prompt.
    return min(max(map(_width, lines)) + 2, width * 85 // 100), min(len(lines) + 3, height * 75 // 100)


def _popup_less() -> str:
    message = "--popup requires less with --mouse support. Run without --popup for plain output."
    executable = shutil.which("less")
    if not executable:
        raise WorkmuxError(message)
    executable = os.path.abspath(executable)
    # Older less versions can exit successfully on an unknown flag.
    try:
        help_output = subprocess.run([executable, "--help"], stdin=subprocess.DEVNULL, capture_output=True,
                                     env={**os.environ, "LESS": ""}, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise WorkmuxError(message) from error
    if help_output.returncode or b"--mouse" not in help_output.stdout.split():
        raise WorkmuxError(message)
    return executable


def request_popup(tmux: Tmux, client: str, action: Action = "reload") -> None:
    """Run one batch and show its completed snapshot on the invoking client."""
    _validate_action(action)
    less = _popup_less()
    pid, width, height = _popup_client(tmux, client)
    if width * 85 // 100 < 3 or height * 75 // 100 < 4:
        raise WorkmuxError(f"tmux client is too small for the Pi {action} popup.")
    table = request_table(tmux, action)
    current_pid, width, height = _popup_client(tmux, client)
    if pid != current_pid:
        raise WorkmuxError(f"tmux client changed during Pi {action}: {client!r}")
    w, h = _popup_size(table, width, height)
    if w < 3 or h < 4:
        raise WorkmuxError(f"tmux client is too small for the Pi {action} popup.")

    with TemporaryDirectory(prefix=f"workmux-pi-{action}-") as directory:
        output = Path(directory) / "results.txt"
        output.write_text(table + "\n", encoding="utf-8")
        # tmux waits for the popup to close, so the file stays readable by less.
        # Pass paths via the environment, not as executable shell text.
        tmux.run("display-popup", "-c", client, "-EE", "-T", f"Pi {action}", "-w", str(w), "-h", str(h),
                 "-e", "LESS=", "-e", "LESSCHARSET=utf-8", "-e", "LESSSECURE=1", "-e", "LESSHISTFILE=-",
                 "-e", f"WORKMUX_PI_LESS={less}", "-e", f"WORKMUX_PI_OUTPUT={output}",
                 'exec "$WORKMUX_PI_LESS" -+F -S --mouse < "$WORKMUX_PI_OUTPUT"')
