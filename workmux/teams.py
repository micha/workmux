"""Launch and manage three-pane Pi teams in dedicated session windows."""

import base64
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
import fcntl
import json
import os
from pathlib import Path
import re
import select
import shutil
import stat
import subprocess
import sys
import time
from uuid import uuid4

from .core import TMUX_EXECUTABLE, Tmux, WorkmuxError, quote_tmux
from .layouts import split_sizes
from .team_worker import (EXPECTED, LEADER, MOUNTS, OWNER, REFUSED, REGISTRATION, SPAWN, START,
                          process_details, process_stat)


_OPTION = "@workmux-team"
_LEGACY_NAME_OPTION = "@workmux-team-name"
_ROLE_OPTION = "@workmux-team-role"
_LEAD = "lead"
_ROLES = (_LEAD, "teammate 1", "teammate 2")
_ROLE_LABELS = (_LEAD, "teammate 1", "teammate 2")
_LEGACY_ROLE_LABELS = ("master", "slave 1", "slave 2")
_MANAGED = "@workmux_team_id"
_STATE = "@workmux_team_generation"
_LAUNCH_ID = "WORKMUX_TEAM_LAUNCH_ID"
_ROLE = "WORKMUX_TEAM_ROLE"
_PROFILE = "@workmux_team_profile"
_CONFIG = ".workmux/config.toml"
_BWRAP_COMMAND = "exec workmux team launch bwrap"
_ID = r"[0-9a-f]{32}"
_NUMBER = r"[0-9]+"
_PROCESS = rf"{_NUMBER}\.{_NUMBER}"
_START_TIMEOUT = 10.0
_STOP_TIMEOUT = 5.0
_POLL = 0.05


def _window(tmux: Tmux, source: str) -> str:
    pane = tmux.pane(source)
    tmux.require_session(pane.session)
    return pane.window


def _metadata(tmux: Tmux, window: str) -> str:
    return tmux.run("show-options", "-wqv", "-t", window, _OPTION)


@dataclass(frozen=True)
class _Team:
    # Ownership/lifecycle are independent of the current launch kind.
    id: str
    directory: str
    retain_workers: bool


@dataclass(frozen=True)
class _Launch:
    shell: str
    profile: str | None
    command: str = ""
    pi_args: tuple[str, ...] = ()
    launcher_args: tuple[str, ...] = ()

    def payload(self, directory: str) -> str:
        return _payload([self.shell, self.profile, directory,
                         os.environ.get("PATH", os.defpath), self.command,
                         (*self.launcher_args, *self.pi_args)])


def _payload(data: object) -> str:
    # Keep arbitrary shell source and literal arguments out of tmux's two
    # rounds of command parsing. Only the pane entry point decodes these.
    return base64.urlsafe_b64encode(json.dumps(data).encode("ascii")).decode("ascii")


def _team(tmux: Tmux, window: str) -> tuple[list[str], _Team, str | None]:
    return _decode_team(_metadata(tmux, window))


def _decode_team(raw: str) -> tuple[list[str], _Team, str | None]:
    if not raw:
        raise WorkmuxError("This window has no team.")
    try:
        data = json.loads(raw)
        ids = data["panes"]
        if (not isinstance(ids, list) or len(ids) != len(_ROLES)
                or not all(re.fullmatch(r"%[0-9]+", pane) for pane in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("invalid pane IDs")
        team = _Team(**data["team"])
        if (not re.fullmatch(_ID, team.id) or not os.path.isabs(team.directory)
                or not isinstance(team.retain_workers, bool)):
            raise ValueError("invalid team configuration")
    except (KeyError, TypeError, ValueError, WorkmuxError) as error:
        raise WorkmuxError("Invalid team metadata. Use workmux team clear to remove it.") from error
    # Older windows may still hold a label; keep it only to clean up the old option.
    legacy_name = data.get("name")
    return ids, team, legacy_name if isinstance(legacy_name, str) else None


def _role_format(ids: list[str], labels: tuple[str, ...] = _ROLE_LABELS) -> str:
    # Evaluate the role against the current pane ID *in this window*. A pane
    # moved out immediately stops matching, with no hooks or stale pane options.
    role_format = ""
    for label, pane in zip(labels, ids):
        # A literal %3 (and higher IDs) can be expanded as a time format.
        same_pane = "#{==:#{s/^%//:pane_id}," + pane.removeprefix("%") + "}"
        role_format += "#{?" + same_pane + "," + label + ",}"
    return role_format


def _unset_owned(tmux: Tmux, window: str, option: str, *values: str | None) -> tuple[str, ...]:
    expected = tuple(value for value in values if value)
    if expected and tmux.run("show-options", "-wqv", "-t", window, option) in expected:
        return ";", "set-option", "-wqu", "-t", window, option
    return ()


def _clear(tmux: Tmux, window: str, ids: list[str] | None = None, legacy_name: str | None = None) -> None:
    # Clear an exact owned label, including from teams created before the rename.
    role_formats = (_role_format(ids), _role_format(ids, _LEGACY_ROLE_LABELS)) if ids is not None else ()
    tmux.run("set-option", "-wqu", "-t", window, _OPTION,
             *_unset_owned(tmux, window, _ROLE_OPTION, *role_formats),
             *_unset_owned(tmux, window, _LEGACY_NAME_OPTION, legacy_name))


# Pi's built-in options take a separate value, which can itself look like a
# naming/resume flag (for instance, an appended prompt). Pi parses any flags
# after its own -- as message text instead.
_PI_VALUE_OPTIONS = frozenset((
    "--provider", "--model", "--api-key", "--system-prompt", "--append-system-prompt",
    "--session-dir", "--models", "--tools", "-t", "--exclude-tools", "-xt", "--thinking",
    "--export", "--extension", "-e", "--skill", "--prompt-template", "--theme",
))
_PI_KEEP_NAME = frozenset(("--name", "-n", "--continue", "-c", "--resume", "-r", "--session"))


def _pi_runtime_args(pi_args: tuple[str, ...]):
    # Pi takes --agent-dir out of the raw argv before its main parser (even
    # when a preceding option would otherwise consume it as a value).
    raw = iter(pi_args)
    for arg in raw:
        if arg == "--agent-dir":
            next(raw, None)
        else:
            yield arg
            if arg == "--":
                yield from raw
                break


def _named_pi_args(name: str, pi_args: tuple[str, ...], *, teammate: str | None = None) -> tuple[str, ...]:
    if not name.strip() or "\x00" in name:
        raise WorkmuxError("A nonempty team task name is required.")
    options = _pi_runtime_args(pi_args)
    fork = session_id = ""
    for option in options:
        if option == "--":
            break
        if option in _PI_KEEP_NAME:
            return pi_args
        if option == "--fork":
            fork = next(options, fork)
        elif option == "--session-id":
            session_id = next(options, session_id)
        elif option in _PI_VALUE_OPTIONS:
            next(options, None)
    # A fork always makes a new copy; with --session-id alone Pi might reopen.
    if session_id and not fork:
        return pi_args
    if teammate is not None:
        name += "-" + teammate.replace(" ", "")
    # Pi inspects some raw tokens (e.g. --agent-dir) without regard to their
    # position. A leading space makes a dash-prefixed name inert; Pi trims it.
    return ("--name", " " + name if name.startswith("-") else name, *pi_args)


def _tmux_literal(value: str) -> str:
    # new-window -n and -c expand formats. Protect format syntax and style
    # markers, and end on the closing brace (not an argv command separator).
    return "#{l:" + value.replace("#", "##").replace("}", "#}").replace(",", "#,") + "}"


@dataclass(frozen=True)
class TeamStart:
    window_id: str
    lead_pane_id: str
    lead_pid: int | None = None


class TeamRegistrationError(WorkmuxError):
    def __init__(self, handle: TeamStart, error: str):
        self.handle = handle
        super().__init__(f"Team window {handle.window_id} was created, but lead Pi registration failed: {error}")


def new_team(tmux: Tmux, source: str | None, name: str, *, profile: str | None = None,
             pi_args: tuple[str, ...] = ()) -> TeamStart:
    lead_args = _named_pi_args(name, pi_args)
    if not source:
        raise WorkmuxError("Run team new from inside a workmux pane.")
    caller = tmux.pane(source)
    tmux.require_session(caller.session)
    directory = os.getcwd()
    lead_token = uuid4().hex
    if profile is not None:
        _require_linux()
        lead_launch = _resolve_launch(directory, profile, pi_args=lead_args)
    else:
        lead_launch = replace(_resolve_plain(directory), pi_args=lead_args)
    team = _Team(uuid4().hex, directory, profile is not None)

    start_directory = _tmux_literal(directory)
    window, lead = tmux.run("new-window", "-ad", "-t", caller.session + ":" + caller.window,
                           "-n", _tmux_literal(name), "-c", start_directory, "-P", "-F",
                           "#{window_id}\t#{pane_id}", "").split("\t")
    target = caller.session + ":" + window
    empty = _eq("pane_pid", "")
    owned = {lead: empty}
    def start_pi(pane: str, role: str, token: str, args: tuple[str, ...]) -> None:
        pane_target = target + "." + pane
        owner = f"{team.id}.{token}"
        # Do not use -k: a manually started job is not ours to replace. The
        # same one-use ownership wrapper serves plain and profile launches.
        owned[pane] = "#{||:" + empty + "," + _marker(owner) + "}"
        launch = replace(lead_launch, pi_args=args)
        _checked(tmux, pane_target, empty,
                 _command("respawn-pane", "-t", pane_target, "-e", f"{SPAWN}={owner}",
                          "-e", f"{_LAUNCH_ID}={token}", "-e", f"{_ROLE}={role}",
                          *_worker_args(window, owner, "pi", launch.payload(directory)), ";",
                          *_stamp(pane_target, owner, token, retain=False)))

    try:
        sidebar = tmux.add_sidebar(lead)
        sidebar_pid = tmux.run("display-message", "-p", "-t", target + "." + sidebar, "#{pane_pid}")
        owned[sidebar] = _all(_eq("@workmux-sidebar", "1"), _eq("pane_pid", sidebar_pid))
        tmux._ensure_focus_hooks(lead)
        try:
            _, left, right = split_sizes(tmux.pane(lead).width, 3)
        except ValueError as error:
            raise WorkmuxError(str(error)) from error
        widths = (left + right + 1, right)
        if profile is not None:
            with _lock(tmux, window):
                _reserve_workers(tmux, window, lead, team, widths, owned)
                owner = f"{team.id}.{lead_token}"
                owned[lead] = "#{||:" + empty + "," + _marker(owner) + "}"
                _checked(tmux, target + "." + lead, empty,
                         _command("respawn-pane", "-t", lead, "-e", f"{SPAWN}={owner}",
                                  "-e", f"{_ROLE}={_LEAD}", "-e", f"{_LAUNCH_ID}={lead_token}",
                                  *_worker_args(window, owner, "launch", lead_launch.payload(directory)),
                                  ";", *_stamp(lead, owner, lead_token, lead_launch.profile)))
        else:
            ids = [lead]
            for width in widths:
                pane = tmux.run("split-window", "-hdP", "-l", str(width), "-c", start_directory,
                                "-t", target + "." + ids[-1], "-F", "#{pane_id}", "")
                ids.append(pane)
                owned[pane] = empty
            tmux.run(*_set(window, _OPTION, json.dumps({"panes": ids, "team": vars(team)}), window=True), ";",
                     *_set(window, _MANAGED, team.id, window=True), ";",
                     *_set(window, _ROLE_OPTION, _role_format(ids), window=True))
            for role, pane in zip(_ROLES, ids):
                if pane == lead:
                    start_pi(pane, role, lead_token, lead_args)
                else:
                    start_pi(pane, role, uuid4().hex, _named_pi_args(name, (), teammate=role))
    except (WorkmuxError, OSError, KeyboardInterrupt):
        with suppress(WorkmuxError, OSError):
            _discard_new_window(tmux, target, owned)
        raise
    # The window is now created. A failed wait must not undo creation, and the
    # caller needs the same handle to inspect it without changing focus.
    handle = TeamStart(window, lead)
    try:
        return replace(handle, lead_pid=_wait_for_lead_pid(tmux, window, lead, lead_token))
    except (WorkmuxError, OSError) as error:
        raise TeamRegistrationError(handle, str(error)) from error
    except KeyboardInterrupt as error:
        raise TeamRegistrationError(handle, "interrupted while waiting.") from error


def _discard_new_window(tmux: Tmux, target: str, owned: dict[str, str]) -> None:
    # In one tmux queue, refuse rollback if someone moved in another pane,
    # repurposed one we reserved, or linked this window into another session.
    pane_owned = "0"
    for pane, guard in owned.items():
        pane_owned = "#{?" + _eq("pane_id", pane) + "," + guard + "," + pane_owned + "}"
    tmux.run("if-shell", "-F", "-t", target,
             _all(_eq("window_linked", "0"), _eq(f"m:*0*,#{{P:{pane_owned}}}", "0")),
             _command("kill-window", "-t", target))


@dataclass(frozen=True)
class _Process:
    pid: int
    start: int

    def __str__(self) -> str:
        return f"{self.pid}.{self.start}"

    def alive(self) -> bool:
        identity = process_stat(self.pid)
        return identity is not None and identity[0] == self.start and identity[1] not in ("Z", "X")


@dataclass(frozen=True)
class _Generation:
    ready: bool
    launches: tuple[str, str]
    processes: tuple[_Process, ...] = ()  # Pi pair if ready; teardown obligations if pending.
    reserved: bool = False

    def __str__(self) -> str:
        kind = "reserved" if self.reserved else "ready" if self.ready else "pending"
        return ":".join((kind, *self.launches, *map(str, self.processes)))

    @classmethod
    def parse(cls, raw: str) -> "_Generation | None":
        if not raw:
            return None
        if not re.fullmatch(rf"(?:ready|pending|reserved):{_ID}:{_ID}(?::{_PROCESS})*", raw):
            raise WorkmuxError("Invalid managed team generation. Use workmux team clear.")
        kind, first, second, *processes = raw.split(":")
        if (kind == "ready" and len(processes) != 2) or (kind == "reserved" and processes):
            raise WorkmuxError("Invalid committed worker generation. Use workmux team clear.")
        return cls(kind == "ready", (first, second),
                   tuple(_Process(*map(int, value.split("."))) for value in processes), kind == "reserved")


@dataclass(frozen=True)
class _Pane:
    id: str
    sidebar: str
    dead: str
    pid: str
    exited: str
    exit_status: str
    exit_signal: str
    owner: str
    leader: str
    start: str
    expected: str
    registration: str
    remain: str
    command: str
    profile: str
    mounts: str

    @property
    def launch(self) -> str:
        return self.owner.partition(".")[2]

    @property
    def process(self) -> _Process:
        return _Process(int(self.leader), int(self.start))


_FIELDS = ("pane_id", "@workmux-sidebar", "pane_dead", "pane_pid", "pane_dead_time", "pane_dead_status",
           "pane_dead_signal", OWNER, LEADER, START, EXPECTED, REGISTRATION, "remain-on-exit",
           "s/[\t\r\n]/ /:pane_start_command", f"s/[\t\r\n]/ /:{_PROFILE}", f"s/[\t\r\n]/ /:{MOUNTS}")


def _var(key: str) -> str:
    return "#{" + key + "}"


def _eq(key: str, value: str) -> str:
    return "#{==:" + _var(key) + "," + value + "}"


def _all(*conditions: str) -> str:
    result = conditions[-1]
    for condition in reversed(conditions[:-1]):
        result = "#{&&:" + condition + "," + result + "}"
    return result


def _command(*args: str) -> str:
    return " ".join(arg if arg == ";" else quote_tmux(arg) for arg in args)


def _set(target: str, option: str, value: str, *, window: bool = False) -> tuple[str, ...]:
    return "set-option", "-w" if window else "-p", "-t", target, option, value


def _checked(tmux: Tmux, target: str, guard: str, action: str) -> None:
    if tmux.run("if-shell", "-F", "-t", target, guard, action + " ; display-message -p accepted") != "accepted":
        raise WorkmuxError(f"Team target {target} changed during the operation; stopped without overwriting it.")


def _snapshot(tmux: Tmux, window: str, team: _Team, *, ids: list[str] | None = None,
              read_generation: bool = True) -> tuple[_Generation | None, dict[str, _Pane]]:
    generation = _var(_STATE) if read_generation else ""
    assignments = _var(_OPTION) if ids is not None else ""
    fmt = "\t".join((_var(_MANAGED), generation, assignments, *map(_var, _FIELDS)))
    panes = {}
    state = None
    for line in tmux.run("list-panes", "-t", window, "-F", fmt).split("\n"):
        row = line.split("\t")
        if len(row) != len(_FIELDS) + 3 or not re.fullmatch(r"%[0-9]+", row[3]):
            raise WorkmuxError("Invalid managed pane metadata. Use workmux team clear.")
        owner, raw, assignments, *fields = row
        if owner != team.id:
            return None, {}
        if not panes:
            if ids is not None and (not assignments or _decode_team(assignments)[:2] != (ids, team)):
                return None, {}
            state = _Generation.parse(raw)
        pane = _Pane(*fields)
        panes[pane.id] = pane
    return state, panes


def _require_linux() -> None:
    message = "Managed teams require Linux with /proc and pidfd support."
    if sys.platform != "linux" or not hasattr(os, "pidfd_open"):
        raise WorkmuxError(message)
    try:
        os.close(os.pidfd_open(os.getpid()))
        if process_stat(os.getpid()) is None:
            raise WorkmuxError(message)
    except OSError as error:
        raise WorkmuxError(message) from error


def _check_directory(directory: str) -> None:
    if not os.path.isdir(directory) or not os.access(directory, os.X_OK):
        raise WorkmuxError(f"Saved team directory is not accessible: {directory!r}")


def _resolve_plain(directory: str) -> _Launch:
    _check_directory(directory)
    pi = shutil.which("pi")
    if pi is None:
        raise WorkmuxError("pi was not found on your PATH.")
    return _Launch(os.path.abspath(pi), None)


def _resolve_launch(directory: str, profile: str, *, pi_args: tuple[str, ...] = ()) -> _Launch:
    if not profile or "\x00" in profile:
        raise WorkmuxError("A nonempty team profile is required.")
    _check_directory(directory)

    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10
        import tomli as tomllib
    config = Path(directory) / _CONFIG
    try:
        with config.open("rb") as source:
            document = tomllib.load(source)
    except (OSError, ValueError) as error:
        raise WorkmuxError(f"Cannot load team profiles from {config}: {error}") from error
    try:
        definition = document["team"]["profiles"][profile]
    except (KeyError, TypeError) as error:
        raise WorkmuxError(f"No team profile {profile!r} in {config}.") from error
    label = f"Team profile {profile!r} in {config}"
    if not isinstance(definition, dict) or definition.keys() - {"command", "read_only", "read_write", "pi_args"}:
        raise WorkmuxError(f"{label} accepts only 'command', 'read_only', 'read_write', and 'pi_args'.")
    command = definition.get("command")
    if not isinstance(command, str) or not command.strip() or "\x00" in command:
        raise WorkmuxError(f"{label} needs a nonempty shell command.")

    launcher_args: list[str] = []
    if definition.keys() - {"command"}:
        if command.strip() != _BWRAP_COMMAND:
            raise WorkmuxError(f"{label} requires command = {_BWRAP_COMMAND!r} when using structured options.")
        for key in ("read_only", "read_write"):
            paths = definition.get(key, [])
            if not isinstance(paths, list) or not all(isinstance(path, str) and path for path in paths):
                raise WorkmuxError(f"{label} needs an array of nonempty path strings for '{key}'.")
            launcher_args.extend(f"--{key.replace('_', '-')}={path}" for path in paths)
        options = definition.get("pi_args", {})
        if not isinstance(options, dict):
            raise WorkmuxError(f"{label} needs a table for 'pi_args'.")
        launcher_args.append("--")
        for key, value in options.items():
            launcher_args.extend((f"--{key.replace('_', '-')}", str(value)))
        if any("\x00" in arg for arg in launcher_args):
            raise WorkmuxError(f"{label} cannot pass a NUL byte in an argument.")
        command = f'{_BWRAP_COMMAND} "$@"'

    shell = shutil.which("sh")
    if shell is None:
        raise WorkmuxError("sh was not found on your PATH; cannot run a team profile command.")
    return _Launch(os.path.abspath(shell), profile, command, pi_args, tuple(launcher_args))


@contextmanager
def _lock(tmux: Tmux, window: str):
    # Fixed per-UID location so callers with different TMPDIR/XDG settings still
    # serialize. Window IDs are not reused in the same tmux server incarnation.
    pid = int(tmux.run("display-message", "-p", "-t", window, "#{pid}"))
    identity = process_stat(pid)
    if identity is None:
        raise WorkmuxError("The tmux server exited.")
    directory = Path("/tmp") / f"workmux-teams-{os.getuid()}"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise WorkmuxError(f"Not a private team lock directory: {directory}")
    path = directory / f"{pid}-{identity[0]}-{window[1:]}.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise WorkmuxError(f"Not a regular team lock: {path}")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise WorkmuxError("Another managed team operation is in progress.") from error
        yield
    finally:
        os.close(fd)


def _owner_error(pane: _Pane | None, team: _Team, *, require_remain: bool = True) -> str | None:
    if pane is None or pane.sidebar not in ("", "0"):
        return "pane is missing, moved, or marked as a sidebar"
    if not re.fullmatch(rf"{team.id}\.{_ID}", pane.owner) or pane.owner not in pane.command:
        return "pane was not started by this team"
    if not re.fullmatch(_NUMBER, pane.leader) or not re.fullmatch(_NUMBER, pane.start):
        return "pane leader identity was not recorded"
    if pane.expected not in ("", pane.launch) or not re.fullmatch(rf"(?:{_ID}:{_NUMBER})?", pane.registration):
        return "pane registration state was changed"
    if (require_remain and pane.remain != "on") or not re.fullmatch(r"[a-z-]+", pane.remain):
        return "pane remain-on-exit changed"
    if pane.dead == "1":
        if (not re.fullmatch(_NUMBER, pane.exited) or not re.fullmatch(r"[0-9]*", pane.exit_status)
                or not re.fullmatch(r"[A-Z0-9]*", pane.exit_signal)):
            return "pane exit cannot be verified"
        if pane.exit_status == str(REFUSED):
            return "pane was respawned without Workmux ownership or profile command exited 125"
    elif pane.dead != "0" or pane.pid != pane.leader or not pane.process.alive():
        return "pane leader was replaced or is exiting"
    return None


def _marker(owner: str) -> str:
    return "#{m:*" + owner + "*,#{pane_start_command}}"


def _guard(window: str, team: _Team, pane: _Pane) -> str:
    fields = [("@workmux-sidebar", pane.sidebar), (OWNER, pane.owner), (LEADER, pane.leader),
              (START, pane.start), (EXPECTED, pane.expected),
              (REGISTRATION, pane.registration), ("remain-on-exit", pane.remain), ("pane_dead", pane.dead)]
    if pane.dead == "1":
        fields.extend((("pane_dead_time", pane.exited), ("pane_dead_status", pane.exit_status),
                       ("pane_dead_signal", pane.exit_signal)))
    else:
        fields.append(("pane_pid", pane.leader))
    return _all(_eq("window_id", window), _eq(_MANAGED, team.id), _marker(pane.owner),
                *(_eq(key, value) for key, value in fields))


def _in_pane_session(process: _Process, leader: _Process) -> bool:
    # A bwrap lead can share host PIDs but lack ptrace access to other panes'
    # environments. In that case require the guarded registration to name a
    # live descendant in the owned pane's original terminal session.
    pid = process.pid
    newest = process.start
    for _ in range(64):
        details = process_details(pid)
        if details is None:
            return False
        start, state, parent, session = details
        if state in ("Z", "X") or session != leader.pid or not leader.start <= start <= newest:
            return False
        if pid == leader.pid:
            return start == leader.start and process.alive()
        if parent <= 1 or parent == pid:
            return False
        pid, newest = parent, start
    return False


def _registered(pane: _Pane) -> _Process | None:
    launch, _, pid = pane.registration.partition(":")
    if launch != pane.launch:
        return None
    pid = int(pid)
    identity = process_stat(pid)
    if identity is None or identity[1] in ("Z", "X"):
        return None
    process = _Process(pid, identity[0])
    try:
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except (FileNotFoundError, ProcessLookupError):
        return None
    except PermissionError:
        if _in_pane_session(process, pane.process):
            return process
        raise
    # Include the launch ID and pane when adopting initial registration. This
    # also distinguishes an unrelated process that reused a stale registered PID.
    if (os.fsencode(f"{_LAUNCH_ID}={launch}") in env and os.fsencode(f"TMUX_PANE={pane.id}") in env
            and process.alive()):
        return process
    return None


def _registrations(ids: list[str], team: _Team, state: _Generation, panes: dict[str, _Pane]
                   ) -> tuple[tuple[_Process, ...] | None, list[str]]:
    reports = []
    diagnostics = []
    for role, pane_id, launch in zip(_ROLES[1:], ids[1:], state.launches):
        pane = panes.get(pane_id)
        error = _owner_error(pane, team, require_remain=False)
        expected_remain = "on" if team.retain_workers or not state.ready else "off"
        if error is None and pane.remain != expected_remain:
            error = "pane remain-on-exit changed"
        if pane and pane.dead == "1" and error is None:
            error = "profile command exited" + (f" with status {pane.exit_status}" if pane.exit_status else "")
        if error is None and (pane.launch != launch or pane.expected != launch):
            error = "launch ID changed"
        process = None
        if error is None:
            try:
                process = _registered(pane)
            except (OSError, OverflowError):
                error = "registered Pi process identity is inaccessible"
        if process:
            reports.append(process)
        description = f"Pi registered (PID {process.pid})" if process else error or "no live Pi registration"
        diagnostics.append(f"{role} ({pane_id}): {description}")
    lead = panes.get(ids[0])
    if not lead or lead.dead != "0" or _owner_error(lead, team, require_remain=False):
        diagnostics.append(f"{_LEAD} ({ids[0]}): original pane is missing, moved, or changed")
        return None, diagnostics
    return (tuple(reports) if len(reports) == 2 else None), diagnostics


def _write_state(tmux: Tmux, window: str, team: _Team, previous: _Generation | None,
                 state: _Generation, panes: list[_Pane] | None = None, *, retain: bool | None = None,
                 lead: _Pane | None = None) -> None:
    commands = [*_set(window, _STATE, str(state), window=True), ";"]
    if retain is not None:
        for pane in panes or []:
            commands.extend((*_set(pane.id, "remain-on-exit", "on" if retain else "off"), ";"))
    action = _command(*commands, "display-message", "-p", "accepted")
    for pane in reversed([*(panes or []), *([lead] if lead else [])]):
        action = _command("if-shell", "-F", "-t", pane.id, _guard(window, team, pane), action)
    guard = _all(_eq("window_id", window), _eq(_MANAGED, team.id), _eq(_STATE, str(previous) if previous else ""))
    if tmux.run("if-shell", "-F", "-t", window, guard, action) != "accepted":
        raise WorkmuxError("Managed team changed before its generation could be updated.")


def _worker_args(window: str, owner: str, operation: str, *args: str) -> tuple[str, ...]:
    return (sys.executable, "-I", str(Path(__file__).resolve().with_name("team_worker.py")), owner,
            TMUX_EXECUTABLE, window, operation, *args)


def _stamp(pane: str, owner: str, expected: str, profile: str | None = None, *,
           retain: bool = True) -> tuple[str, ...]:
    return (*_set(pane, "remain-on-exit", "on" if retain else "off"), ";", *_set(pane, OWNER, owner), ";",
            "set-option", "-pF", "-t", pane, LEADER, "#{pane_pid}", ";", *_set(pane, START, ""), ";",
            *_set(pane, EXPECTED, expected), ";", *_set(pane, REGISTRATION, ""), ";",
            *_set(pane, _PROFILE, json.dumps(profile) if profile is not None else ""), ";",
            "set-option", "-pqu", "-t", pane, MOUNTS, ";",
            "set-option", "-pqu", "-t", pane, "@workmux_team_context")


def _respawn(tmux: Tmux, window: str, team: _Team, pane: _Pane, operation: str,
             token: str, role: str = "", launch: _Launch | None = None) -> None:
    error = _owner_error(pane, team)
    if error:
        raise WorkmuxError(f"Worker {pane.id}: {error}")
    owner = f"{team.id}.{token}"
    args = ["respawn-pane", "-t", pane.id, "-e", f"{SPAWN}={owner}"]
    if pane.dead != "1":
        args.append("-k")
    expected = ""
    worker = ()
    if launch is not None:
        expected = token
        args.extend(("-e", f"{_LAUNCH_ID}={token}", "-e", f"{_ROLE}={role}"))
        worker = (launch.payload(team.directory),)
    args.extend((*_worker_args(window, owner, operation, *worker), ";",
                 *_stamp(pane.id, owner, expected, launch.profile if launch else None)))
    _checked(tmux, pane.id, _guard(window, team, pane), _command(*args))


def _wait_stopped(tmux: Tmux, window: str, team: _Team, ids: list[str],
                  owners: dict[str, str], handles: list[int]) -> list[_Pane]:
    poll = select.poll()
    for fd in handles:
        poll.register(fd, select.POLLIN)
    deadline = time.monotonic() + _STOP_TIMEOUT
    while True:
        for fd, _ in poll.poll(0):
            poll.unregister(fd)
            handles.remove(fd)
            os.close(fd)
        _, panes = _snapshot(tmux, window, team, ids=ids)
        workers = [panes.get(pane) for pane in owners]
        for pane, (pane_id, owner) in zip(workers, owners.items()):
            if not pane or pane.owner != owner or owner not in pane.command:
                raise WorkmuxError(f"Worker {pane_id} changed during teardown; no new profiles were started.")
        if not handles and all(pane.dead == "1" for pane in workers):
            for role, pane in zip(_ROLES[1:], workers):
                error = _owner_error(pane, team)
                if error:
                    raise WorkmuxError(f"{role}: {error}")
            return workers
        if time.monotonic() >= deadline:
            raise WorkmuxError("Worker teardown did not complete; no new profiles were started.")
        time.sleep(_POLL)


def _close_registration(tmux: Tmux, window: str, team: _Team, pane: _Pane) -> None:
    if pane.expected:
        _checked(tmux, pane.id, _guard(window, team, pane), _command(*_set(pane.id, EXPECTED, "")))


def _run_generation(tmux: Tmux, window: str, ids: list[str], team: _Team, previous: _Generation | None,
                    panes: dict[str, _Pane], worker_launches: tuple[_Launch, ...]) -> str:
    lead = panes[ids[0]]
    workers = []
    old = set(previous.processes if previous else ())
    for role, pane_id in zip(_ROLES[1:], ids[1:]):
        pane = panes.get(pane_id)
        error = _owner_error(pane, team, require_remain=False)
        expected_remain = "on" if team.retain_workers or (previous and not previous.ready) else "off"
        if error is None and pane.remain != expected_remain:
            error = "pane remain-on-exit changed"
        if error:
            raise WorkmuxError(f"{role} ({pane_id}): {error}")
        workers.append(pane)
        old.add(pane.process)
        process = _registered(pane)
        if process:
            old.add(process)
    state = _Generation(False, (uuid4().hex, uuid4().hex), tuple(sorted(old, key=str)))
    handles = []
    try:
        for process in old:
            if not process.alive():
                continue
            try:
                fd = os.pidfd_open(process.pid)
            except ProcessLookupError:
                continue
            if process.alive():  # Reject a PID reused between stat and pidfd_open.
                handles.append(fd)
            else:
                os.close(fd)
        # Retention and the pending generation commit together after checking
        # both panes. An interrupted reset must leave retryable worker slots.
        _write_state(tmux, window, team, previous, state, workers, retain=True, lead=lead)
        workers = [replace(pane, remain="on") for pane in workers]
        # Close both slots before parking either pane. Keep the old process
        # identities in tmux so interruption can't forget a live old worker.
        for pane in workers:
            _close_registration(tmux, window, team, pane)
        owners = {}
        for pane in workers:
            owners[pane.id] = pane.owner
            if pane.dead == "0":
                token = uuid4().hex
                _respawn(tmux, window, team, replace(pane, expected=""), "park", token)
                owners[pane.id] = f"{team.id}.{token}"
        workers = _wait_stopped(tmux, window, team, ids, owners, handles)
        stopped = replace(state, processes=())
        _write_state(tmux, window, team, state, stopped, workers, lead=lead)
        state = stopped
        for role, pane, token, launch in zip(_ROLES[1:], workers, state.launches, worker_launches):
            _respawn(tmux, window, team, pane, "launch", token, role, launch)
        deadline = time.monotonic() + _START_TIMEOUT
        while True:
            current, panes = _snapshot(tmux, window, team, ids=ids)
            if current != state:
                raise WorkmuxError("Managed team changed during startup.")
            pair, errors = _registrations(ids, team, state, panes)
            if pair:
                _write_state(tmux, window, team, state, replace(state, ready=True, processes=pair),
                             [panes[pane_id] for pane_id in ids[1:]], retain=team.retain_workers,
                             lead=lead)
                return json.dumps(dict(zip(_ROLES[1:], (process.pid for process in pair))))
            if (time.monotonic() >= deadline or any(pane not in panes or panes[pane].dead == "1" for pane in ids[1:])):
                raise WorkmuxError("Worker startup failed: " + "; ".join(errors))
            time.sleep(_POLL)
    except (WorkmuxError, OSError, KeyboardInterrupt):
        # A failed round leaves diagnostic terminal output/owned processes in
        # place. Close pending IDs, not registrations (needed to verify retry).
        for pane_id, token in zip(ids[1:], state.launches):
            with suppress(WorkmuxError, OSError):
                # Close this round's unique slot even if the runtime exited or
                # changed while the startup snapshot was in flight.
                owner = f"{team.id}.{token}"
                guard = _all(_eq("window_id", window), _eq(_MANAGED, team.id),
                             _eq(OWNER, owner), _marker(owner), _eq(EXPECTED, token))
                tmux.run("if-shell", "-F", "-t", pane_id, guard, _command(*_set(pane_id, EXPECTED, "")))
        raise
    finally:
        for fd in handles:
            os.close(fd)


def reset_team(tmux: Tmux, source: str, profile: str | None, name: str, *, pi_args: tuple[str, ...] = ()) -> str:
    worker_args = tuple(_named_pi_args(name, pi_args, teammate=role) for role in _ROLES[1:])
    _require_linux()
    window = _window(tmux, source)
    with _lock(tmux, window):
        ids, team, _ = _team(tmux, window)
        if source != ids[0]:
            raise WorkmuxError("Run team reset from the team's original lead pane.")
        launch = _resolve_launch(team.directory, profile) if profile is not None else _resolve_plain(team.directory)
        worker_launches = tuple(replace(launch, pi_args=args) for args in worker_args)
        state, panes = _snapshot(tmux, window, team, ids=ids)
        if (source not in panes or panes[source].dead != "0"
                or (state is None and team.retain_workers)):
            raise WorkmuxError("Managed team state or original lead pane is missing.")
        if error := _owner_error(panes[source], team, require_remain=False):
            raise WorkmuxError(f"Original lead pane: {error}")
        return _run_generation(tmux, window, ids, team, state, panes, worker_launches)


def _reserve_workers(tmux: Tmux, window: str, lead: str, team: _Team,
                     widths: tuple[int, int], owned: dict[str, str]) -> None:
    ids = [lead]
    for width in widths:
        owner = f"{team.id}.{uuid4().hex}"
        pane = tmux.run("split-window", "-hdP", "-l", str(width), "-c",
                        _tmux_literal(team.directory), "-t", window + "." + ids[-1],
                        "-F", "#{pane_id}", "-e", f"{SPAWN}={owner}", *_worker_args(window, owner, "reserve"))
        ids.append(pane)
        owned[pane] = _marker(owner)
        _checked(tmux, pane, _all(_eq("window_id", window), _marker(owner), _eq("pane_dead", "0")),
                 _command(*_stamp(pane, owner, "")))
    data = json.dumps({"panes": ids, "team": vars(team)})
    tmux.run(*_set(window, _OPTION, data, window=True), ";", *_set(window, _MANAGED, team.id, window=True),
             ";", *_set(window, _ROLE_OPTION, _role_format(ids), window=True))
    deadline = time.monotonic() + _STOP_TIMEOUT
    while True:
        _, panes = _snapshot(tmux, window, team, ids=ids)
        if all(pane in panes and panes[pane].start for pane in ids[1:]):
            break
        if time.monotonic() >= deadline:
            raise WorkmuxError("Could not establish ownership of both reserved worker panes.")
        time.sleep(_POLL)
    first, second = (panes[pane] for pane in ids[1:])
    _write_state(tmux, window, team, None, _Generation(False, (first.launch, second.launch), reserved=True),
                 [first, second])


def _clear_owned(tmux: Tmux, window: str, ids: list[str], team: _Team,
                 legacy_name: str | None = None) -> None:
    panes = {}
    retained = team.retain_workers
    with suppress(WorkmuxError):
        state = _Generation.parse(tmux.run("show-options", "-wqv", "-t", window, _STATE))
        retained = retained or bool(state and not state.ready)
    with suppress(WorkmuxError):
        _, panes = _snapshot(tmux, window, team, read_generation=False)
    for pane_id in ids:
        pane = panes.get(pane_id)
        portable_owned = (pane and not pane.start and pane.dead == "0" and pane.pid == pane.leader
                          and re.fullmatch(rf"{team.id}\.{_ID}", pane.owner) and pane.owner in pane.command)
        if pane and (portable_owned or not _owner_error(pane, team, require_remain=False)):
            commands = []
            options = [EXPECTED, REGISTRATION, OWNER, LEADER, START, _PROFILE, MOUNTS, "@workmux_team_context"]
            # Plain clear historically leaves its explicit off policy alone.
            # Release only Workmux-owned retention, not a user's later on edit.
            if pane.remain == "on" and (team.retain_workers or (retained and pane_id in ids[1:])):
                options.append("remain-on-exit")
            for option in options:
                commands.extend(("set-option", "-pqu", "-t", pane.id, option, ";"))
            with suppress(WorkmuxError):
                _checked(tmux, pane.id, _guard(window, team, pane), _command(*commands[:-1]))
    _clear(tmux, window, ids, legacy_name)
    tmux.run("if-shell", "-F", "-t", window, _eq(_MANAGED, team.id),
             _command("set-option", "-wqu", "-t", window, _STATE, ";", "set-option", "-wqu", "-t", window, _MANAGED))


# Pane options can survive a manual respawn. Also require the launch token in
# the pane's start command and a registered process in that job's session.
_SLOT = _all(_var(EXPECTED), _marker(_var(EXPECTED)))


@dataclass(frozen=True)
class _Slot:
    leader: str
    expected: str
    registration: str

    def pid(self) -> int | None:
        launch, _, reported = self.registration.partition(":")
        if launch != self.expected or not re.fullmatch(r"[1-9][0-9]*", reported):
            return None
        try:
            pid, leader = int(reported), int(self.leader)
            # Use procfs where available to exclude zombies; getsid keeps plain
            # team discovery portable and permits Pi to be a launcher child.
            identity = process_details(pid) if sys.platform == "linux" else None
            if identity is not None:
                if identity[1] not in ("Z", "X") and identity[3] == leader:
                    return pid
            elif os.getsid(pid) == leader:
                return pid
        except (OSError, OverflowError, ValueError):
            pass
        return None


# Shared by team discovery and the server-wide sidebar snapshot. Keep the
# ownership guard identical without resolving sidebar panes one at a time.
LIVE_SLOT_FORMAT = "\t".join((*map(_var, ("pane_pid", EXPECTED, REGISTRATION)),
                              _all(_var(_OPTION), _SLOT, _eq("pane_dead", "0"),
                                   "#{!:#{@workmux-sidebar}}")))


class TeamMembership:
    """Verify team facts from LIVE_SLOT_FORMAT once per activity sample."""

    def __init__(self):
        self.assignments: dict[str, list[str]] = {}
        self.registrations: dict[_Slot, int | None] = {}

    def member(self, pane: str, metadata: str, leader: str, expected: str,
               registration: str, valid: str) -> tuple[int, int] | None:
        """Return the assigned role index and live Pi PID, never a guessed role."""
        if valid != "1" or not re.fullmatch(_ID, expected):
            return None
        if metadata not in self.assignments:
            try:
                self.assignments[metadata] = _decode_team(metadata)[0]
            except (WorkmuxError, RecursionError):
                self.assignments[metadata] = []
        panes = self.assignments[metadata]
        if pane not in panes:
            return None
        slot = _Slot(leader, expected, registration)
        if slot not in self.registrations:
            self.registrations[slot] = slot.pid()
        pid = self.registrations[slot]
        return (panes.index(pane), pid) if pid is not None else None


def _live_slots(tmux: Tmux, window: str, *, timeout: float | None = None) -> dict[str, _Slot]:
    fmt = _var("pane_id") + "\t" + LIVE_SLOT_FORMAT
    slots = {}
    for line in tmux.run("list-panes", "-t", window, "-F", fmt, timeout=timeout).splitlines():
        fields = line.split("\t")
        if len(fields) == 5:
            pane, leader, expected, registration, valid = fields
            if valid == "1" and re.fullmatch(_ID, expected):
                slots[pane] = _Slot(leader, expected, registration)
    return slots


def _wait_for_lead_pid(tmux: Tmux, window: str, lead: str, launch: str) -> int:
    deadline = time.monotonic() + _START_TIMEOUT
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            slot = _live_slots(tmux, window, timeout=remaining).get(lead)
        except subprocess.TimeoutExpired:
            break
        if slot is None or slot.expected != launch:
            raise WorkmuxError(f"lead pane {lead} exited, moved, or changed.")
        if (pid := slot.pid()) is not None:
            return pid
        time.sleep(max(0.0, min(_POLL, deadline - time.monotonic())))
    raise WorkmuxError(f"no registration within {_START_TIMEOUT:g}s. Check pane {lead} and install or update "
                       "the Workmux Pi extension (`workmux pi install`).")


def _plain_pair(slots: dict[str, _Slot], ids: list[str]) -> dict[str, int] | None:
    pair = {}
    for role, pane in zip(_ROLES[1:], ids[1:]):
        if pane not in slots or (pid := slots[pane].pid()) is None:
            return None
        pair[role] = pid
    return pair


def team_status(tmux: Tmux, source: str | None = None, *, window: str | None = None, as_json: bool = False) -> str:
    if window is None:
        if not source:
            raise WorkmuxError("Pass a source pane or a team window ID.")
        window = _window(tmux, source)
    else:
        if not re.fullmatch(r"@[0-9]+", window):
            raise WorkmuxError("Pass a stable tmux window ID (for example, @12) to --window.")
        managed_link = _all(_eq("@workmux", "1"), _eq("window_id", window))
        if not tmux.run("list-windows", "-a", "-f", managed_link, "-F", "#{window_id}"):
            raise WorkmuxError(f"Window {window} is not in a workmux session on this server.")
    ids, team, _ = _team(tmux, window)
    pair = None
    state, panes = _snapshot(tmux, window, team, ids=ids)
    slots = _live_slots(tmux, window) if state is None or not as_json else {}
    if state and state.ready:
        registrations, _ = _registrations(ids, team, state, panes)
        if registrations == state.processes:
            pair = dict(zip(_ROLES[1:], (process.pid for process in registrations)))
    elif state is None and not team.retain_workers and panes:
        # Initial plain teams are discovered read-only, without committing a
        # generation or waiting for either teammate during creation.
        pair = _plain_pair(slots, ids)
    if as_json:
        return json.dumps(pair)
    lead_slot = slots.get(ids[0])
    lead_pid = lead_slot.pid() if lead_slot else None
    present = {pane.id for pane in tmux.panes(window) if not pane.sidebar}
    rows = []
    for index, (role, pane_id) in enumerate(zip(_ROLES, ids)):
        pane = panes.get(pane_id)
        details = []
        if pane_id not in present:
            details.append("missing")
        elif pane and pane.dead == "1":
            details.append("exited")
        if pane_id in present:
            pid = (pair or {}).get(role) if index else lead_pid
            if pid is not None:
                details.append(f"PID {pid}")
        if not _owner_error(pane, team, require_remain=False):
            if state and state.reserved and index and pane.launch == state.launches[index - 1] and pane.dead == "0":
                details.append("reserved; not started")
            if pane.profile:
                with suppress(ValueError):
                    selected = json.loads(pane.profile)
                    if isinstance(selected, str):
                        details.append("profile " + json.dumps(selected))
            if pane.dead == "0" and pane.mounts:
                with suppress(ValueError):
                    mounts = json.loads(pane.mounts)
                    if isinstance(mounts, dict):
                        for mode in ("read-only", "read-write"):
                            paths = mounts.get(mode)
                            if isinstance(paths, list) and paths and all(isinstance(path, str) for path in paths):
                                details.append(f"{mode}: " + ", ".join(map(json.dumps, paths)))
        status = " (" + "; ".join(details) + ")" if details else ""
        rows.append(f"{role}\t{pane_id}" + status)
    if state and not pair and not state.reserved:
        rows.append("Workers: no current pair")
    if team.retain_workers or any(pane.profile for pane in panes.values()):
        rows.append("Profile config: " + json.dumps(str(Path(team.directory) / _CONFIG)))
    return "\n".join(rows)


def kill_team(tmux: Tmux, source: str | None = None, *, window: str | None = None) -> None:
    if window is not None:
        if not re.fullmatch(r"@[0-9]+", window):
            raise WorkmuxError("Pass a stable tmux window ID (for example, @12) to --window.")
        target = window
    else:
        if source is None or not re.fullmatch(r"%[0-9]+", source):
            raise WorkmuxError("Set a valid TMUX_PANE by running inside tmux, or pass --window ID.")
        target = source
    # tmux resolves a %pane ID to its containing window at execution time.
    tmux.run("kill-window", "-t", target)


def refresh_team(tmux: Tmux, source: str) -> None:
    window = _window(tmux, source)
    ids, _, legacy_name = _team(tmux, window)
    tmux.run(*_set(window, _ROLE_OPTION, _role_format(ids), window=True),
             *_unset_owned(tmux, window, _LEGACY_NAME_OPTION, legacy_name))


def clear_team(tmux: Tmux, source: str) -> None:
    window = _window(tmux, source)
    if sys.platform == "linux":
        # Resolve only after acquiring the lock: an empty window may be in the
        # middle of managed creation, before its team metadata is published.
        with _lock(tmux, window):
            _clear_current(tmux, window)
    else:
        _clear_current(tmux, window)


def _clear_current(tmux: Tmux, window: str) -> None:
    try:
        ids, team, legacy_name = _team(tmux, window)
    except WorkmuxError:
        _clear(tmux, window)
        return
    _clear_owned(tmux, window, ids, team, legacy_name)
