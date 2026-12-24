"""Owned pane reports and leases; ownership never crosses the public wire."""

import ctypes
from dataclasses import dataclass, replace
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import TYPE_CHECKING

from .core import WorkmuxError, quote_tmux

if TYPE_CHECKING:
    from .core import Tmux


VALUES = ("idle", "working", "waiting", "completed", "error", "interrupted")
OWNER = "@workmux_agent_owner"
REPORT = "@workmux-agent"
LEASE_SECONDS = 45.0
_SETTLEMENTS = ("completed", "error", "interrupted")
_MAX_COUNTER = (1 << 127) - 1  # Far beyond native nanosecond clocks and report sequences.
_MAX_PID = (1 << 31) - 1  # POSIX pid_t and Darwin's proc_pidinfo take signed int PIDs.


class _BSDInfo(ctypes.Structure):
    _fields_ = [("prefix", ctypes.c_uint32 * 12),
                ("comm", ctypes.c_char * 16), ("name", ctypes.c_char * 32),
                ("suffix", ctypes.c_uint32 * 6),
                ("seconds", ctypes.c_uint64), ("microseconds", ctypes.c_uint64)]


@lru_cache(maxsize=1)
def _darwin_reader():
    function = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True).proc_pidinfo
    function.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int)
    function.restype = ctypes.c_int
    return function


@dataclass(frozen=True)
class Process:
    birth: int
    session: int


def process_identity(pid: int) -> Process | None:
    """Read native process birth/session identity without invoking a subprocess.

    A PID alone is insufficient: it can survive in pane options after reuse.
    Unknown platforms fail closed rather than accepting unverifiable ownership.
    """
    if type(pid) is not int or not 0 < pid <= _MAX_PID:
        return None
    try:
        if sys.platform == "linux":
            fields = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
            if fields[0] in (b"Z", b"X"):
                return None
            return Process(int(fields[19]), int(fields[3]))
        if sys.platform == "darwin":
            info = _BSDInfo()
            if _darwin_reader()(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info):
                return None
            if info.prefix[1] == 5:  # SZOMB
                return None
            return Process(info.seconds * 1_000_000 + info.microseconds, os.getsid(pid))
    except (OSError, ValueError, IndexError, OverflowError, AttributeError):
        return None
    return None


def _identity(pid: int, cache: dict[int, Process | None]) -> Process | None:
    if pid not in cache:
        cache[pid] = process_identity(pid)
    return cache[pid]


def _positive(value, maximum: int = _MAX_COUNTER) -> bool:
    return type(value) is int and 0 < value <= maximum


def _binding(binding, pane_pid: str, cache: dict[int, Process | None]) -> bool:
    if (not isinstance(binding, dict) or not re.fullmatch(r"[1-9][0-9]{0,9}", pane_pid)
            or not all(_positive(binding.get(key), _MAX_PID) for key in ("pid", "leader"))
            or not all(_positive(binding.get(key)) for key in ("birth", "leader_birth"))
            or binding["leader"] != int(pane_pid)):
        return False
    publisher = _identity(binding["pid"], cache)
    leader = _identity(binding["leader"], cache)
    return (publisher is not None and leader is not None
            and publisher.birth == binding["birth"] and leader.birth == binding["leader_birth"]
            and publisher.session == binding["leader"] and publisher.birth >= leader.birth)


def read_report(value: str, pane_pid: str, *, now: float | None = None,
                processes: dict[int, Process | None] | None = None) -> dict | None:
    """Return only projection facts from a validated manual or owned report."""
    try:
        data = json.loads(value)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    phase, settlement = data.get("phase"), data.get("settlement")
    if (phase not in ("working", "waiting", "idle") or "settlement" not in data
            or settlement not in (*_SETTLEMENTS, None)
            or (phase != "idle" and settlement is not None)):
        return None
    cache = processes if processes is not None else {}
    binding = data.get("publisher")
    if binding is not None:
        if not _binding(binding, pane_pid, cache):
            return None
        updated = data.get("updated")
        if type(updated) not in (int, float) or not 0 <= updated <= _MAX_COUNTER:
            return None
        try:
            age = float(time.monotonic() if now is None else now) - float(updated)
        except (OverflowError, TypeError, ValueError):
            return None
        health = "stale" if phase != "idle" and (age < 0 or age >= LEASE_SECONDS) else "current"
    else:
        pid = data.get("pid")
        if pid is not None:
            if not _positive(pid, _MAX_PID):
                return None
            identity = _identity(pid, cache)
            if identity is None or not _positive(data.get("birth")) or data["birth"] != identity.birth:
                return None
        # An ordinary cleared claim is not an activity fact.
        if phase == "idle" and settlement is None:
            return None
        health = "manual"
    roots = data.get("roots", [])
    if not isinstance(roots, list) or not roots:
        roots = [None]
    roots = tuple(dict.fromkeys(root if isinstance(root, str) and os.path.isabs(root) else None for root in roots))
    return {"phase": phase, "settlement": settlement, "health": health,
            "roots": roots if any(root is not None for root in roots) else ()}


@dataclass(frozen=True)
class Owner:
    epoch: int
    instance: str
    seq: int
    pid: int
    birth: int
    leader: int
    leader_birth: int
    released: bool = False

    def encode(self) -> str:
        return ":".join(map(str, (self.epoch, self.instance, self.seq, self.pid, self.birth,
                                  self.leader, self.leader_birth, int(self.released))))

    @classmethod
    def decode(cls, raw: str) -> "Owner | None":
        if not raw:
            return None
        if not re.fullmatch(r"[1-9][0-9]{0,38}:[a-f0-9]{32}(?::[1-9][0-9]{0,38}){5}:[01]", raw):
            raise WorkmuxError("Invalid agent ownership metadata; refusing to overwrite it.")
        epoch, instance, seq, pid, birth, leader, leader_birth, released = raw.split(":")
        result = cls(int(epoch), instance, int(seq), int(pid), int(birth), int(leader),
                     int(leader_birth), released == "1")
        if (not all(_positive(n) for n in (result.epoch, result.seq, result.birth, result.leader_birth))
                or not all(_positive(n, _MAX_PID) for n in (result.pid, result.leader))):
            raise WorkmuxError("Invalid agent ownership metadata; refusing to overwrite it.")
        return result

    def binding(self) -> dict[str, int]:
        return {"pid": self.pid, "birth": self.birth, "leader": self.leader, "leader_birth": self.leader_birth}


@dataclass(frozen=True)
class Target:
    pane: str
    server: int
    started: str
    leader: int
    owner: str


def _target(tmux: "Tmux", pane: str) -> Target:
    if not re.fullmatch(r"%[0-9]+", pane):
        raise WorkmuxError("Agent reports require a stable pane ID.")
    fmt = "\t".join(("#{pane_id}", "#{pid}", "#{start_time}", "#{pane_pid}",
                       "#{pane_dead}", "#{@workmux-sidebar}", "#{" + OWNER + "}"))
    raw = tmux.read("display-message", "-p", "-t", pane, fmt, timeout=1.0, max_output=4096)
    fields = raw.split("\t")
    if (len(fields) != 7 or fields[0] != pane or fields[4] != "0" or fields[5] == "1"
            or not all(re.fullmatch(r"[1-9][0-9]{0,38}", fields[i]) for i in (1, 2, 3))
            or not all(_positive(int(fields[i]), _MAX_PID) for i in (1, 3))):
        raise WorkmuxError("Agent report requires a live content pane (not a sidebar) on the selected server.")
    Owner.decode(fields[6])
    return Target(pane, int(fields[1]), fields[2], int(fields[3]), fields[6])


def _eq(key: str, value: str) -> str:
    return "#{==:#{" + key + "}," + value + "}"


def _guard(target: Target) -> str:
    # Every interpolated value is validated to contain no format delimiters.
    conditions = [_eq("pane_id", target.pane), _eq("pid", str(target.server)),
                  _eq("start_time", target.started), _eq("pane_pid", str(target.leader)),
                  _eq("pane_dead", "0"), "#{!=:#{@workmux-sidebar},1}", _eq(OWNER, target.owner)]
    result = conditions[-1]
    for condition in reversed(conditions[:-1]):
        result = "#{&&:" + condition + "," + result + "}"
    return result


def _command(*args: str) -> str:
    return " ".join(quote_tmux(arg) for arg in args)


def _mutate(tmux: "Tmux", target: Target, report: dict | None, owner: Owner | None) -> None:
    commands = []
    if owner is not None:
        commands.append(_command("set-option", "-p", "-t", target.pane, OWNER, owner.encode()))
    if report is None:
        commands.append(_command("set-option", "-pu", "-t", target.pane, REPORT))
    else:
        commands.append(_command("set-option", "-p", "-t", target.pane, REPORT,
                                 json.dumps(report, separators=(",", ":"))))
    commands.append("display-message -p accepted")
    output = tmux.read("if-shell", "-F", "-t", target.pane, _guard(target), " ; ".join(commands),
                       timeout=1.0, max_output=4096)
    if output != "accepted":
        raise WorkmuxError("Agent target or ownership changed; report rejected.")


def publish(tmux: "Tmux", pane: str, value: str, *, server_pid: int, pid: int,
            instance: str, epoch: int, seq: int) -> None:
    """Apply one complete publisher value, only if ownership still permits it."""
    if (value not in (*VALUES, "exit") or not all(_positive(n) for n in (epoch, seq))
            or not all(_positive(n, _MAX_PID) for n in (server_pid, pid))
            or not re.fullmatch(r"[0-9a-f]{32}", instance)):
        raise WorkmuxError("Invalid agent publisher command.")
    target = _target(tmux, pane)
    if target.server != server_pid:
        raise WorkmuxError("The tmux server incarnation changed; report rejected.")
    publisher, leader, server = (process_identity(n) for n in (pid, target.leader, target.server))
    if (publisher is None or leader is None or server is None or publisher.session != target.leader
            or publisher.birth < max(leader.birth, server.birth)):
        raise WorkmuxError("Cannot verify the publisher process in the live content pane.")
    previous = Owner.decode(target.owner)
    owner = Owner(epoch, instance, seq, pid, publisher.birth, target.leader, leader.birth)
    if previous is None:
        if value == "exit":
            raise WorkmuxError("No matching agent publisher owns this pane.")
    elif previous.instance == instance:
        if (previous.epoch != epoch or previous.seq >= seq or previous.released
                or previous.binding() != owner.binding()):
            raise WorkmuxError("Obsolete agent publisher update rejected.")
    elif value == "exit" or epoch <= previous.epoch:
        raise WorkmuxError("Obsolete agent publisher ownership rejected.")
    report = None
    if value != "exit":
        report = {"phase": "idle" if value in _SETTLEMENTS else value,
                  "settlement": value if value in _SETTLEMENTS else None,
                  "publisher": owner.binding(), "updated": time.monotonic()}
    else:
        owner = replace(owner, released=True)
    # Repeat native evidence immediately before the tmux CAS. The pane PID and
    # ownership are then rechecked inside tmux's synchronous mutation queue.
    if (process_identity(pid) != publisher or process_identity(target.leader) != leader
            or process_identity(target.server) != server):
        raise WorkmuxError("Agent process incarnation changed; report rejected.")
    _mutate(tmux, target, report, owner)


def _possibly_owned(owner: Owner, target: Target) -> bool:
    if owner.released or owner.leader != target.leader:
        return False
    for pid, birth in ((owner.leader, owner.leader_birth), (owner.pid, owner.birth)):
        identity = process_identity(pid)
        if identity is not None:
            if identity.birth != birth or (pid == owner.pid and identity.session != target.leader):
                return False
        else:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except (OSError, OverflowError):
                pass  # Inaccessible is not evidence that a publisher exited.
    return True


def manual_state(tmux: "Tmux", pane: str, value: str, pid: int | None = None,
                 root: str | list[str] | None = None) -> None:
    """Write an unleased manual fact without taking a live publisher's claim."""
    if value not in VALUES or (pid is not None and not _positive(pid, _MAX_PID)):
        raise WorkmuxError("Invalid manual agent state or PID.")
    roots = [root] if isinstance(root, str) else root or []
    if any(not isinstance(path, str) or not os.path.isabs(path) for path in roots):
        raise WorkmuxError("Agent roots must be absolute directory paths.")
    target = _target(tmux, pane)
    previous = Owner.decode(target.owner)
    if previous is not None and _possibly_owned(previous, target):
        raise WorkmuxError("A live publisher owns this pane; manual state cannot replace or clear it.")
    owner = replace(previous, released=True) if previous is not None else None
    report = None
    if value != "idle":
        report = {"phase": "idle" if value in _SETTLEMENTS else value,
                  "settlement": value if value in _SETTLEMENTS else None}
        if pid is not None:
            identity = process_identity(pid)
            if identity is None:
                raise WorkmuxError("Cannot verify the manual agent PID.")
            report.update(pid=pid, birth=identity.birth)
        if roots:
            report["roots"] = sorted({os.path.realpath(path) for path in roots})
    _mutate(tmux, target, report, owner)
