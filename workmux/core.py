"""tmux operations; no terminal rendering or global mutable state."""

import importlib.util
import json
import math
import os
import re
import selectors
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from .layouts import Cell, LAYOUTS, content_needs_balance, parse_layout, protect_sidebar, window_layout

if TYPE_CHECKING:
    from .integration import EnableResult


class WorkmuxError(Exception):
    """An actionable error suitable for display at the CLI boundary."""


@dataclass(frozen=True)
class Session:
    id: str
    name: str
    directory: str
    checkout_max_depth: int | None = None


AGENT_STATES = ("idle", "working", "attention", "finished")
_AGENT_PRIORITY = {"finished": 1, "working": 2, "attention": 3}


@dataclass(frozen=True)
class Window:
    session: str
    id: str
    index: int
    name: str
    state: str
    pane: str | None = None
    roots: tuple[str | None, ...] = ()
    title: str | None = None
    pane_index: int | None = None
    # Visible agent panes with their own roots; this window aggregates them.
    agents: tuple["Window", ...] = ()
    # Utilization is accepted only for a verified live team pane, not a window.
    team_context: float | None = None


def _team_context(value: str, launch: str, pid: int) -> float | None:
    try:
        report = json.loads(value)
    except (ValueError, TypeError):
        return None
    if (not isinstance(report, dict) or report.get("launch") != launch
            or type(report.get("pid")) is not int or report["pid"] != pid):
        return None
    percent = report.get("percent")
    if type(percent) not in (int, float) or percent < 0:
        return None
    try:
        return float(percent) if math.isfinite(percent) else None
    except OverflowError:
        return None


def _agent_state(value: str, alive: dict[int, bool]) -> str | None:
    try:
        report = json.loads(value)
    except (ValueError, TypeError):
        return None
    if not isinstance(report, dict):
        return None
    state = report.get("state")
    if not isinstance(state, str) or state not in _AGENT_PRIORITY:
        return None
    pid = report.get("pid")
    if pid is not None:
        if type(pid) is not int or pid <= 0:
            return None
        if pid not in alive:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive[pid] = False
            except PermissionError:
                alive[pid] = True
            except (OSError, OverflowError):
                alive[pid] = False
            else:
                alive[pid] = True
        if not alive[pid]:
            return None
    return state


_PANE_BORDER_VISIBLE = ("#{?#{m:*-floating,#{pane-border-status}},#{pane_floating_flag},"
                        "#{!=:#{pane-border-status},off}}")
# list-panes evaluates formats in the pane's context without running #() jobs.
_PANE_BORDER_TEXT = ("#{?#{&&:#{||:#{@workmux-agent},#{@workmux_team_registration}}," + _PANE_BORDER_VISIBLE + "},"
                     "#{s/[\t\r\n]/ /;T:pane-border-format},}")
_ACTIVITY_FORMAT = (
    "#{session_id}\t#{window_id}\t#{window_index}\t#{window_flags}\t#{pane_id}"
    "\t#{@workmux-sidebar}\t#{pane_dead}\t#{@workmux-agent}"
    "\t#{pane_index}\t#{s/[\t\r\n]/ /:pane_title}\t" + _PANE_BORDER_TEXT + "\t#{s/[\r\n]/ /:window_name}"
)


_SESSION_FORMAT = (
    "#{session_id}\t#{session_name}\t#{@workmux-dir}\t#{@workmux}"
    "\t#{@workmux-checkout-max-depth}"
)
_CHECKOUT_WINDOW_FORMAT = "#{session_id}\t#{window_id}\t#{@workmux-checkout}"


def _activity_format(*, extended: bool = False) -> str:
    # Import lazily: teams uses Tmux, while both readers share its portable
    # launch-registration guard and process-identity checks.
    from .teams import _LIVE_SLOT_FORMAT

    prefix = "#{@workmux}\t#{@workmux-agent-indicator}\t" if extended else ""
    return (prefix + "#{s/[\t\r\n]/ /:@workmux-team}\t" + _LIVE_SLOT_FORMAT
            + "\t#{s/[\t\r\n]/ /:@workmux_team_context}\t" + _ACTIVITY_FORMAT)


@dataclass(frozen=True)
class ActivitySnapshot:
    windows: list[Window]
    publisher: str | None
    indicators: dict[tuple[str, str], str]


@dataclass(frozen=True)
class SidebarSnapshot:
    sessions: list[Session]
    activity: ActivitySnapshot
    checkout_windows: dict[tuple[str, str], str]
    previous_sessions: dict[str, str]


def _sessions(output: str) -> list[Session]:
    result = []
    for line in output.split("\n"):
        fields = line.split("\t")
        if len(fields) == 5 and fields[3] == "1":
            try:
                depth = int(fields[4])
            except ValueError:
                depth = None
            if depth is not None and depth < 0:
                depth = None
            result.append(Session(*fields[:3], checkout_max_depth=depth))
    return sorted(result, key=lambda session: session.name)


def _previous_sessions(rows: list[str], sessions: list[Session]) -> dict[str, str]:
    ids = {session.name: session.id for session in sessions}
    clients: dict[str, list[str]] = {}
    for row in rows:
        session, separator, previous = row.partition("\t")
        if separator:
            clients.setdefault(session, []).append(previous)
    # History is per client. Like sidebar selection, don't guess which client
    # to use if multiple clients are attached to the same session.
    return {session: ids[names[0]] for session, names in clients.items()
            if len(names) == 1 and names[0] in ids and ids[names[0]] != session}


def _checkout_windows(output: str) -> dict[tuple[str, str], str]:
    result = {}
    for line in output.split("\n"):
        fields = line.split("\t", 2)
        if len(fields) != 3:
            continue
        session, window, value = fields
        if not value:
            continue
        try:
            path = json.loads(value)
        except ValueError:
            continue
        if isinstance(path, str) and os.path.isabs(path):
            result.setdefault((session, path), window)
    return result


def _activity_snapshot(output: str) -> ActivitySnapshot:
    rows = []
    publishers = set()
    indicators = {}
    for line in output.split("\n"):
        fields = line.split("\t", 2)
        if len(fields) != 3:
            continue
        managed, indicator, row = fields
        panes = row.split("\t", 17)
        if len(panes) != 18:
            continue
        rows.append(row)
        if managed == "1":
            session, window, _, _, pane, sidebar, dead = panes[6:13]
            indicators.setdefault((session, window), indicator)
            if sidebar == "1" and dead != "1":
                publishers.add(pane)
    publisher = min(publishers, key=lambda pane: int(pane[1:]), default=None)
    return ActivitySnapshot(_attention_windows("\n".join(rows)), publisher, indicators)


def _agent_title(pane_index: str, title: str, border: str) -> str | None:
    # The stock border repeats the number and may include mouse controls.
    stock = f'{pane_index}#[default] "{title}"'
    base = border.strip().removeprefix("#[reverse]")
    if base == stock or base.startswith(stock + "#[align=right]#[range=control|"):
        return title.strip() or None
    # tmux styles are not text; doubled hashes escape literal style markers.
    plain = re.sub(r"##|#\[[^\]]*\]", lambda match: "#" if match[0] == "##" else "", border)
    return plain.strip() or title.strip() or None


def _attention_windows(output: str) -> list[Window]:
    from .teams import _ID, _Slot, _decode_team

    windows = {}
    roots = {}
    agents = {}
    alive = {}
    assignments = {}
    registrations = {}
    roles = {}
    for line in output.split("\n"):
        fields = line.split("\t", 17)
        if len(fields) != 18:
            continue
        metadata, leader, expected, registration, valid, context = fields[:6]
        session, window, index, flags, pane, sidebar, dead, report, pane_index, title, border, name = fields[6:]
        try:
            index = int(index)
        except ValueError:
            continue
        key = (session, window)
        native = "alert" if any(flag in flags for flag in "!#~") else "idle"
        current = windows.get(key, Window(session, window, index, name, native))
        state = _agent_state(report, alive) if sidebar != "1" and dead != "1" else None
        role = None
        percent = None
        if valid == "1" and sidebar != "1" and dead != "1" and re.fullmatch(_ID, expected):
            if metadata not in assignments:
                try:
                    assignments[metadata] = _decode_team(metadata)[0]
                except WorkmuxError:
                    assignments[metadata] = []
            if pane in assignments[metadata]:
                identity = (leader, expected, registration)
                if identity not in registrations:
                    registrations[identity] = _Slot(*identity).pid()
                if registrations[identity] is not None:
                    role = assignments[metadata].index(pane)
                    roles[(session, window, pane)] = role
                    percent = _team_context(context, expected, registrations[identity])
        pane_roots = []
        if state:
            data = json.loads(report)
            reported = data.get("roots", [data.get("root")])
            if not isinstance(reported, list) or not reported:
                reported = [None]
            for root in reported:
                root = root if isinstance(root, str) and os.path.isabs(root) else None
                if root not in pane_roots:
                    pane_roots.append(root)
                if root not in roots.setdefault(key, []):
                    roots[key].append(root)
        # Passive states classify pending alerts; working remains visible alone.
        if state in ("attention", "finished") and native != "alert":
            state = None
        if state is None and role is not None:
            state = "idle"
        if state:
            agent = Window(session, window, index, name, state, pane,
                        roots=tuple(pane_roots) if any(root is not None for root in pane_roots) else (),
                        title=_agent_title(pane_index, title, border),
                        pane_index=int(pane_index) if pane_index.isdecimal() else None,
                        team_context=percent)
            agents.setdefault(key, []).append(agent)
            if _AGENT_PRIORITY.get(state, 0) > _AGENT_PRIORITY.get(current.state, 0):
                current = agent
        windows[key] = current

    def agent_order(agent: Window) -> tuple[int, int]:
        role = roles.get((agent.session, agent.id, agent.pane))
        return (0, role) if role is not None else (1, -_AGENT_PRIORITY[agent.state])

    return sorted((replace(window, agents=tuple(sorted(agents.get(key, ()), key=agent_order)),
                           team_context=None, roots=tuple(roots.get(key, ()))
                           if any(root is not None for root in roots.get(key, ())) else ())
                   for key, window in windows.items() if window.state != "idle" or agents.get(key)),
                  key=lambda window: (window.session, window.index))


@dataclass(frozen=True)
class Pane:
    id: str
    session: str
    window: str
    sidebar: bool
    active: bool
    width: int
    window_width: int
    zoomed: bool
    directory: str
    preferred_sidebar_width: int = 36
    window_panes: int = 0


def validate_name(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 /_-]{0,63}", name):
        raise WorkmuxError("Use 1–64 letters, digits, spaces, slashes, underscores or hyphens; start with a letter or digit.")
    return name


def _session_path(directory: str) -> Path:
    path = Path(directory).expanduser().resolve()
    if any(character in str(path) for character in "\t\r\n"):
        raise WorkmuxError("Session directories cannot contain tabs or newlines.")
    return path


def validate_directory(directory: str, *, create: bool = False) -> str:
    path = _session_path(directory)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir():
        raise WorkmuxError(f"Directory does not exist: {path}")
    return str(path)


def tmux_argument(value: str) -> str:
    """Quote trailing semicolons for tmux's argv parser, not for a shell."""
    return value[:-1] + "\\;" if value.endswith(";") else value


def quote_tmux(value: str) -> str:
    """Quote a tmux command-string argument separately from any shell quoting."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("\n", "\\n") + '"'


def sidebar_width(window_width: int, preferred: int = 36) -> int:
    return min(max(4, preferred), max(4, window_width - 20))


# Optional package builds may pin this executable without changing the user's PATH.
TMUX_EXECUTABLE = "tmux"


def tmux_socket(server: str | None, socket: str | None) -> str | None:
    return socket or (None if server else os.environ.get("TMUX", "").rsplit(",", 2)[0] or None)


class Tmux:
    def __init__(self, *, server: str = "workmux", socket: str | None = None,
                 start_server: bool = True, timeout: float | None = None):
        self.server = server
        self.socket = socket
        self.start_server = start_server
        self.timeout = timeout

    @property
    def selector(self) -> list[str]:
        return ["-S", self.socket] if self.socket else ["-L", self.server]

    def run(self, *args: str, input: str | None = None, missing_ok: bool = False,
            timeout: float | None = None) -> str:
        startup = [] if self.start_server else ["-N"]
        try:
            result = subprocess.run(
                [TMUX_EXECUTABLE, *self.selector, *startup, "-f", os.devnull, *args], input=input, text=True,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
                timeout=self.timeout if timeout is None else timeout,
            )
        except FileNotFoundError as error:
            raise WorkmuxError("tmux is not installed. Install tmux 3.8 or newer.") from error
        if result.returncode:
            message = result.stderr.strip()
            # An empty, not-yet-started dedicated server is normal for discovery.
            if missing_ok and ("no server running" in message or (
                "error connecting" in message and (
                    "No such file or directory" in message or "Connection refused" in message
                )
            )):
                return ""
            raise WorkmuxError(message or f"tmux command failed: {args[0]}")
        return result.stdout.rstrip("\n")

    def read(self, *args: str, timeout: float = 3.0, max_output: int = 16 * 1024 * 1024) -> str:
        """Read one command queue with bounded time and captured bytes.

        Unlike discovery, a failed or missing server is always an error. Never
        include captured payloads in diagnostics: names and options can be private.
        """
        startup = [] if self.start_server else ["-N"]
        command = [TMUX_EXECUTABLE, *self.selector, *startup, "-f", os.devnull, *args]
        deadline = time.monotonic() + timeout
        try:
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except FileNotFoundError as error:
            raise WorkmuxError("tmux is not installed. Install tmux 3.8 or newer.") from error
        output = bytearray()
        diagnostics = 0
        assert process.stdout is not None and process.stderr is not None
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ, True)
                selector.register(process.stderr, selectors.EVENT_READ, False)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise WorkmuxError("tmux read timed out.")
                    for key, _ in selector.select(remaining):
                        size = len(output) if key.data else diagnostics
                        limit = max_output if key.data else 64 * 1024
                        chunk = os.read(key.fd, min(65536, limit - size + 1))
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        if size + len(chunk) > limit:
                            raise WorkmuxError("tmux read exceeded its output limit.")
                        if key.data:
                            output.extend(chunk)
                        else:
                            diagnostics += len(chunk)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise WorkmuxError("tmux read timed out.")
            try:
                returncode = process.wait(timeout=remaining)
            except subprocess.TimeoutExpired as error:
                raise WorkmuxError("tmux read timed out.") from error
            if returncode:
                raise WorkmuxError(f"Cannot read the selected tmux server (exit status {returncode}).")
            try:
                return output.decode("utf-8").rstrip("\n")
            except UnicodeDecodeError as error:
                raise WorkmuxError("tmux returned invalid UTF-8.") from error
        finally:
            if process.poll() is None:
                process.kill()  # Only this read-only tmux client, never a pane process.
            process.wait()
            process.stdout.close()
            process.stderr.close()

    def enable(self, target: str, client: str | None = None) -> "EnableResult":
        try:
            from .integration import Integration
        except ModuleNotFoundError as error:
            if error.name not in ("tree_sitter", "tree_sitter_tmux"):
                raise
            raise WorkmuxError("Install workmux's dependencies, or use nix-shell for checkout usage.") from error
        return Integration(self).enable(target, client)

    def dispatch(self, token: str, target: str) -> None:
        from .integration import Integration
        Integration(self).dispatch(token, target)

    def _ensure_focus_hooks(self, pane_id: str) -> None:
        from .integration import ensure_focus_hooks
        pane = self.pane(pane_id)
        ensure_focus_hooks(self, [pane.window])

    def helper(self, *args: str, portable: bool = False) -> str:
        selector = ["--socket", self.socket] if self.socket else ["--server", self.server]
        if portable:
            return shlex.join(["workmux", *selector, *args])
        pythonpath = [str(Path(__file__).resolve().parent.parent)]
        # Pin module discovery explicitly: tmux may have been started without the
        # invoking environment. Nix can put each dependency in a separate directory.
        for module in ("tree_sitter", "tree_sitter_tmux"):
            spec = importlib.util.find_spec(module)
            if spec is not None and spec.origin:
                pythonpath.append(str(Path(spec.origin).resolve().parent.parent))
        path = os.pathsep.join(dict.fromkeys(pythonpath))
        return shlex.join(["env", f"PYTHONPATH={path}", sys.executable, "-m", "workmux",
                           *selector, *args])

    def sessions(self) -> list[Session]:
        return _sessions(self.run("list-sessions", "-F", _SESSION_FORMAT, missing_ok=True))

    def session_name_taken(self, name: str) -> bool:
        return name in self.run("list-sessions", "-F", "#{session_name}", missing_ok=True).splitlines()

    def sidebar_snapshot(self) -> SidebarSnapshot:
        """Collect all server-wide sidebar data with one client command queue."""
        output = self.run("list-sessions", "-F", "S\t" + _SESSION_FORMAT, ";",
                          "list-panes", "-a", "-F", "P\t" + _activity_format(extended=True), ";",
                          "list-windows", "-a", "-F", "W\t" + _CHECKOUT_WINDOW_FORMAT, ";",
                          "list-clients", "-F", "C\t#{session_id}\t#{client_last_session}",
                          missing_ok=True)
        rows = {"S": [], "P": [], "W": [], "C": []}
        for line in output.split("\n"):
            tag, _, row = line.partition("\t")
            if tag in rows:
                rows[tag].append(row)
        sessions = _sessions("\n".join(rows["S"]))
        return SidebarSnapshot(sessions, _activity_snapshot("\n".join(rows["P"])),
                               _checkout_windows("\n".join(rows["W"])),
                               _previous_sessions(rows["C"], sessions))

    def report_agent_state(self, target: str, state: str, pid: int | None = None,
                           root: str | list[str] | None = None) -> None:
        if state not in AGENT_STATES:
            raise WorkmuxError(f"Unknown agent state: {state}")
        if pid is not None and pid <= 0:
            raise WorkmuxError("Agent PID must be positive.")
        roots = [root] if isinstance(root, str) else root or []
        if any(not isinstance(path, str) or not os.path.isabs(path) for path in roots):
            raise WorkmuxError("Agent roots must be absolute directory paths.")
        pane = self.pane(target)
        if pane.sidebar:
            raise WorkmuxError("Agent state must target a content pane, not a sidebar.")
        # Reports can precede enable; only managed sessions display them.
        if state == "idle":
            self.run("set-option", "-pu", "-t", pane.id, "@workmux-agent")
        else:
            report = {"state": state}
            if pid is not None:
                report["pid"] = pid
            if roots:
                normalized = sorted({os.path.realpath(path) for path in roots})
                if len(normalized) == 1:
                    report["root"] = normalized[0]
                else:
                    report["roots"] = normalized
            self.run("set-option", "-p", "-t", pane.id, "@workmux-agent", json.dumps(report))

    def attention_windows(self) -> list[Window]:
        """Aggregate agent reports and native alerts in one server-wide snapshot."""
        return _attention_windows(self.run("list-panes", "-a", "-F", _activity_format(), missing_ok=True))

    def activity_snapshot(self) -> ActivitySnapshot:
        """Read sidebar activity, publisher election, and window caches together."""
        return _activity_snapshot(self.run("list-panes", "-a", "-F", _activity_format(extended=True),
                                           missing_ok=True))

    @staticmethod
    def _pane_format() -> str:
        return ("#{pane_id}\t#{session_id}\t#{window_id}\t#{@workmux-sidebar}\t#{pane_active}"
                "\t#{pane_width}\t#{window_width}\t#{window_zoomed_flag}\t#{pane_current_path}"
                "\t#{@workmux-sidebar-width}\t#{window_panes}")

    @staticmethod
    def _parse_pane(line: str, target: str) -> Pane:
        fields = line.split("\t")
        if len(fields) != 11 or not fields[0]:
            raise WorkmuxError(f"Cannot resolve pane: {target}")
        try:
            preferred_width = int(fields[9]) if fields[9] else 36
        except ValueError:
            preferred_width = 36
        return Pane(fields[0], fields[1], fields[2], fields[3] == "1", fields[4] == "1",
                    int(fields[5]), int(fields[6]), fields[7] == "1", fields[8], preferred_width, int(fields[10]))

    def pane(self, target: str) -> Pane:
        line = self.run("display-message", "-p", "-t", target, self._pane_format())
        return self._parse_pane(line, target)

    def panes(self, window: str) -> list[Pane]:
        # A single snapshot avoids resolving IDs individually while shells exit.
        lines = self.run("list-panes", "-t", window, "-F", self._pane_format()).splitlines()
        return [self._parse_pane(line, window) for line in lines]

    def require_session(self, session: str) -> Session:
        for record in self.sessions():
            if record.id == session:
                return record
        raise WorkmuxError("This session is not managed by workmux.")

    def content_or_none(self, pane: Pane) -> Pane | None:
        if not pane.sidebar:
            return pane
        candidates = [item for item in self.panes(pane.window) if not item.sidebar]
        saved = self.run("show-options", "-wqv", "-t", pane.window, "@workmux-last-content")
        for candidate in candidates:
            if candidate.id == saved:
                return candidate
        return candidates[0] if candidates else None

    def content(self, pane: Pane) -> Pane:
        content = self.content_or_none(pane)
        if content is None:
            raise WorkmuxError("This window has no content pane. Create a new window.")
        return content

    def close_empty_window(self, pane: Pane) -> None:
        """Close an owned sidebar-only window, including the session's final window."""
        # A shared sidebar's pane ID can resolve through a non-workmux session.
        managed_link = "#{&&:#{==:#{@workmux},1},#{==:#{window_id}," + pane.window + "}}"
        sessions = self.run("list-windows", "-a", "-f", managed_link, "-F", "#{session_id}").splitlines()
        if not sessions:
            return
        window = sessions[0] + ":" + pane.window
        target = window + "." + pane.id
        # Recheck ownership and pane count in tmux before closing all links.
        condition = ("#{&&:#{==:#{@workmux},1},"
                     "#{&&:#{==:#{@workmux-sidebar},1},#{==:#{window_panes},1}}}")
        self.run("if-shell", "-F", "-t", target, condition,
                 "kill-window -t " + shlex.quote(window))

    def add_sidebar(self, content_id: str) -> str:
        pane = self.pane(content_id)
        width = sidebar_width(pane.window_width, pane.preferred_sidebar_width)
        sidebar = self.run(
            "split-window", "-hbf", "-d", "-l", str(width),
            "-t", content_id, "-P", "-F", "#{pane_id}", self.helper("sidebar", "run"),
        )
        try:
            self.run("set-option", "-p", "-t", sidebar, "@workmux-sidebar", "1")
            self.run("set-option", "-w", "-t", pane.window, "@workmux-last-content", content_id)
            self.run("select-pane", "-t", content_id)
        except WorkmuxError:
            self.run("kill-pane", "-t", sidebar)
            raise
        return sidebar

    def reload_sidebars(self) -> int:
        """Respawn owned sidebar panes on this server using the invoking installation."""
        output = self.run("list-panes", "-a", "-F",
                          "#{pane_id}\t#{session_id}\t#{window_id}\t#{@workmux}\t#{@workmux-sidebar}",
                          missing_ok=True)
        seen = set()
        restarted = 0
        command = quote_tmux(self.helper("sidebar", "run"))
        condition = "#{&&:#{==:#{@workmux},1},#{==:#{@workmux-sidebar},1}}"
        for line in output.splitlines():
            fields = line.split("\t")
            if len(fields) != 5 or fields[3:] != ["1", "1"]:
                continue
            pane, session, window = fields[:3]
            if pane in seen:
                continue
            seen.add(pane)
            target = session + ":" + window + "." + pane
            # Recheck ownership in tmux's command queue. Respawning keeps the
            # pane ID, geometry, focus, and options; never kill/recreate a pane.
            try:
                result = self.run("if-shell", "-F", "-t", target, condition,
                                  f"respawn-pane -k -t {pane} {command} ; display-message -p 1")
            except WorkmuxError as error:
                if str(error).startswith(("can't find pane:", "can't find window:", "can't find session:")):
                    continue  # A window/session may close after the snapshot.
                raise
            restarted += result == "1"
        return restarted

    def new_session(self, name: str, directory: str, *, create_directory: bool = False,
                    reuse_existing: bool = False) -> str:
        name = validate_name(name)
        existing = [session for session in self.sessions() if session.name == name]
        if existing:
            if not reuse_existing:
                raise WorkmuxError(f"Session already exists: {name}")
            path = str(_session_path(directory))
            matches = [session for session in existing if session.directory == path]
            if not matches:
                raise WorkmuxError(f"Session {name!r} already exists with a different directory.")
            return matches[0].id
        directory = validate_directory(directory, create=create_directory)
        server_has_sessions = bool(self.run("list-sessions", "-F", "#{session_id}", missing_ok=True))
        dedicated = self.run("show-options", "-sqv", "@workmux-configured", missing_ok=True) == "1"
        # Keep the bootstrap window large enough even when no client is attached.
        content = self.run("new-session", "-d", "-s", name, "-c", tmux_argument(directory),
                           "-x", "120", "-y", "40", "-P", "-F", "#{pane_id}")
        session = self.pane(content).session
        try:
            for option, value in (("@workmux", "1"), ("@workmux-dir", directory)):
                self.run("set-option", "-t", session, option, tmux_argument(value))
            integrated = self.run("show-options", "-sqv", "@workmux-integrated") == "1"
            if integrated:
                self.run("set-option", "-t", session, "@workmux-enabled", "1")
            elif server_has_sessions and not dedicated:
                self.enable(content)
                return session
            else:
                self._configure_defaults()
            self.add_sidebar(content)
            self._ensure_focus_hooks(content)
        except WorkmuxError:
            self.run("kill-session", "-t", session)
            raise
        return session

    def new_window(self, target: str, name: str) -> str:
        validate_name(name)
        pane = self.pane(target)
        session = self.require_session(pane.session)
        content = self.run("new-window", "-d", "-t", session.id + ":", "-n", name,
                           "-c", tmux_argument(session.directory), "-P", "-F", "#{pane_id}")
        try:
            self.add_sidebar(content)
            self._ensure_focus_hooks(content)
        except WorkmuxError:
            self.run("kill-window", "-t", self.pane(content).window)
            raise
        self.run("select-window", "-t", self.pane(content).window)
        return content

    def checkout_windows(self) -> dict[tuple[str, str], str]:
        """Read explicit window associations in one snapshot, never infer from cwd."""
        return _checkout_windows(self.run("list-windows", "-a", "-F", _CHECKOUT_WINDOW_FORMAT,
                                          missing_ok=True))

    def select_checkout(self, session: str, directory: str, source_pane: str,
                        client: str | None = None) -> None:
        from .checkouts import checkout_root, contains

        record = self.require_session(session)
        directory = validate_directory(directory)
        if not contains(record.directory, directory, strict=True) or checkout_root(directory) != directory:
            raise WorkmuxError("This checkout no longer belongs beneath the selected session directory.")
        source = self.pane(source_pane)
        self.require_session(source.session)
        if client is None:
            clients = self.run("list-clients", "-t", source.session, "-F", "#{client_name}").splitlines()
            if len(clients) != 1:
                raise WorkmuxError("Checkout selection requires exactly one attached client in this session.")
            client = clients[0]
        window = self.checkout_windows().get((session, directory))
        if window is not None:
            try:
                usable = any(not pane.sidebar for pane in self.panes(session + ":" + window))
            except WorkmuxError:
                usable = False
            if not usable:
                window = None
        if window is None:
            content = self.run("new-window", "-d", "-t", session + ":", "-n", tmux_argument(Path(directory).name),
                               "-c", tmux_argument(directory), "-P", "-F", "#{pane_id}")
            window = self.pane(content).window
            try:
                self.run("set-option", "-w", "-t", window, "@workmux-checkout", json.dumps(directory))
                self.add_sidebar(content)
                self._ensure_focus_hooks(content)
            except WorkmuxError:
                self.run("kill-window", "-t", session + ":" + window)
                raise
        self.select_window(session, window, source_pane, client)

    def toggle_sidebar(self, target: str) -> None:
        pane = self.pane(target)
        self.require_session(pane.session)
        if pane.sidebar:
            content = self.content_or_none(pane)
            if content is None:
                return  # The sidebar may briefly be alone while its window is closing.
            destination = content.id
        else:
            self.run("set-option", "-w", "-t", pane.window, "@workmux-last-content", pane.id)
            sidebars = [item for item in self.panes(pane.window) if item.sidebar]
            if not sidebars:
                raise WorkmuxError("No sidebar in this window. Create windows with workmux window new.")
            destination = sidebars[0].id
        self.run("select-pane", "-t", destination)

    def split(self, target: str, direction: str) -> str:
        pane = self.pane(target)
        self.require_session(pane.session)
        content = self.content(pane)
        created = self.run("split-window", "-h" if direction == "right" else "-v",
                           "-t", content.id, "-c", tmux_argument(content.directory), "-P", "-F", "#{pane_id}")
        self.run("set-option", "-w", "-t", pane.window, "@workmux-last-content", created)
        return created

    def retile(self, target: str, preset: str) -> None:
        if preset == "balance":
            self.balance(target)
            return
        order: list[str] = []
        for attempt in range(3):
            if attempt:
                time.sleep(0.05)
            try:
                self._retile_once(target, preset, order)
                return
            except WorkmuxError as error:
                if not re.match(r"have [0-9]+ panes but need [0-9]+:", str(error)):
                    raise
                if attempt == 2:
                    raise WorkmuxError(
                        f"Could not arrange the layout after 3 attempts because the pane count kept changing: {error}"
                    ) from error

    def _retile_once(self, target: str, preset: str, order: list[str]) -> None:
        # A rejected select-layout may already have swapped panes. Keep the
        # intended content order, but rebuild commands from fresh physical topology.
        pane = self.pane(target)
        self.require_session(pane.session)
        panes = self.panes(pane.window)
        sidebars = [item for item in panes if item.sidebar]
        if len(sidebars) != 1:
            raise WorkmuxError("Retiling requires exactly one sidebar in the window.")
        sidebar = sidebars[0]
        content_ids = [item.id for item in panes if not item.sidebar]
        if not order:
            order.extend(self.run("show-options", "-wqv", "-t", pane.window, "@workmux-pane-order").split())
        order[:] = [pane_id for pane_id in order if pane_id in content_ids]
        order.extend(pane_id for pane_id in content_ids if pane_id not in order)
        if preset in ("next", "previous"):
            current = self.run("show-options", "-wqv", "-t", pane.window, "@workmux-layout")
            index = LAYOUTS.index(current) if current in LAYOUTS else 0
            preset = LAYOUTS[(index + (1 if preset == "next" else -1)) % len(LAYOUTS)]
        width, height = map(int, self.run(
            "display-message", "-p", "-t", pane.window, "#{window_width} #{window_height}",
        ).split())
        main_width = self.run("display-message", "-p", "-t", pane.window, "#{main-pane-width}")
        main_height = self.run("display-message", "-p", "-t", pane.window, "#{main-pane-height}")
        try:
            layout = window_layout(
                preset, sidebar.id, order, width, height,
                sidebar_width(width, pane.preferred_sidebar_width), main_width, main_height,
            )
        except ValueError as error:
            raise WorkmuxError(str(error)) from error

        self._apply_layout(pane, panes, layout,
                           "set-option", "-w", "-t", pane.window, "@workmux-layout", preset, ";",
                           "set-option", "-w", "-t", pane.window, "@workmux-pane-order", " ".join(order))

    def balance(self, target: str) -> None:
        pane = self.pane(target)
        self.require_session(pane.session)
        panes = self.panes(pane.window)
        sidebars = [item for item in panes if item.sidebar]
        if len(sidebars) != 1:
            raise WorkmuxError("Balancing requires exactly one sidebar in the window.")
        scrollbars = self.run("display-message", "-p", "-t", pane.id, "#{pane-scrollbars}")
        if scrollbars not in ("", "off", "0"):
            raise WorkmuxError("Pane balancing with scrollbars is unsupported; use a named workmux layout.")
        content = self.content(pane)
        border = self.run("display-message", "-p", "-t", pane.id, "#{pane-border-status}")
        raw = self.run("display-message", "-p", "-t", pane.id, "#{window_layout}")
        try:
            layout = protect_sidebar(parse_layout(raw), sidebars[0].id)
            needs_balance = content_needs_balance(layout, content.id, border)
        except ValueError as error:
            raise WorkmuxError(str(error)) from error
        # Native -E climbs to ancestors until it finds an uneven group. Do not
        # call it when all content ancestors are even: it would resize the sidebar.
        tail = ("select-layout", "-E", "-t", content.id) if needs_balance else ()
        self._apply_layout(pane, panes, layout, *tail)

    def _apply_layout(self, pane: Pane, panes: list[Pane], layout: Cell, *tail: str) -> None:
        actual = [item.id for item in panes]
        if set(actual) != set(layout.pane_ids()):
            raise WorkmuxError("Panes changed while arranging the layout. Retry the operation.")
        commands = []
        if pane.zoomed:
            commands.extend(["resize-pane", "-Z", "-t", pane.id, ";"])
        # Legacy select-layout assigns cells by pane-list order, ignoring serialized IDs.
        # Arrange that order to match the tree, including mirrored main-pane layouts.
        for index, desired in enumerate(layout.pane_ids()):
            if actual[index] != desired:
                other = actual.index(desired)
                commands.extend(["swap-pane", "-d", "-s", desired, "-t", actual[index], ";"])
                actual[index], actual[other] = actual[other], actual[index]
        active = next(item.id for item in panes if item.active)
        commands.extend([
            "select-layout", "-t", pane.window, layout.dump(), ";",
            "select-pane", "-t", active,
        ])
        if tail:
            commands.extend([";", *tail])
        self.run(*commands)

    def select_session(self, session: str, source_pane: str, client: str | None = None) -> None:
        self.require_session(session)
        source = self.pane(source_pane)
        self.require_session(source.session)
        if client is None:
            clients = self.run("list-clients", "-t", source.session, "-F", "#{client_name}").splitlines()
            if len(clients) != 1:
                raise WorkmuxError("Session selection requires exactly one attached client in this session.")
            client = clients[0]
        self.run("switch-client", "-c", client, "-t", session)
        # Retain the destination's selected window and active content pane.
        active = self.pane(session + ":")
        if active.sidebar:
            content = self.content_or_none(active)
            if content is not None:
                self.run("select-pane", "-t", content.id)

    def select_window(self, session: str, window: str, source_pane: str, client: str | None = None,
                      *, destination_pane: str | None = None) -> None:
        self.require_session(session)
        source = self.pane(source_pane)
        self.require_session(source.session)
        # A session-qualified ID rejects stale rows or a window from another session.
        target = session + ":" + window
        panes = self.panes(target)
        if not panes or any(pane.session != session or pane.window != window for pane in panes):
            raise WorkmuxError("This window no longer belongs to the selected session.")
        if destination_pane is not None and not any(
            pane.id == destination_pane and not pane.sidebar for pane in panes
        ):
            raise WorkmuxError("This agent pane no longer belongs to the selected window.")
        if client is None:
            clients = self.run("list-clients", "-t", source.session, "-F", "#{client_name}").splitlines()
            if len(clients) != 1:
                raise WorkmuxError("Window selection requires exactly one attached client in this session.")
            client = clients[0]
        preferred = destination_pane
        if preferred is None:
            # Only infer a preferred pane for rows that target the whole window.
            preferred = next((record.pane for record in self.attention_windows()
                              if record.session == session and record.id == window), None)
        # Select the destination window before switching sessions, avoiding an unrelated
        # window being focused (and having its native alerts acknowledged) on the way.
        self.run("select-window", "-t", target)
        if source.session != session:
            self.run("switch-client", "-c", client, "-t", session)
        active = self.pane(target)
        content = next((pane for pane in panes if pane.id == preferred and not pane.sidebar), None)
        content = content or self.content_or_none(active)
        if content is not None:
            self.run("select-pane", "-t", content.id)

    def repair_width(self, target: str) -> Pane:
        pane = self.pane(target)
        if pane.sidebar and not pane.zoomed:
            if pane.window_panes == 1:
                return pane  # Empty windows are closed by the sidebar; never resize a sole pane.
            desired = sidebar_width(pane.window_width, pane.preferred_sidebar_width)
            if pane.width != desired:
                self.run("resize-pane", "-t", pane.id, "-x", str(desired))
                return replace(pane, width=desired)
        return pane

    def _default_config(self) -> str:
        context = ["--pane", "#{pane_id}"]

        def binding(key: str, *args: str) -> str:
            # Successful CLI output would otherwise open tmux's output view in the source pane.
            command = self.helper(*args, *context, portable=True) + " >/dev/null"
            # tmux configuration quoting is separate from shell quoting.
            quoted = quote_tmux(command)
            return f"bind-key {key} run-shell -b {quoted}"

        layout_bindings = [
            binding("M-1", "layout", "even-horizontal"),
            binding("M-2", "layout", "even-vertical"),
            binding("M-3", "layout", "main-horizontal"),
            binding("M-4", "layout", "main-vertical"),
            binding("M-5", "layout", "tiled"),
            binding("M-6", "layout", "main-horizontal-mirrored"),
            binding("M-7", "layout", "main-vertical-mirrored"),
            binding("Space", "layout", "next"),
            binding("M-Space", "layout", "previous"),
            binding("E", "layout", "balance"),
        ]
        return "\n".join([
            "# Internal defaults for a dedicated workmux server.",
            "set-option -g status-position top",
            "set-option -g mouse on",
            "set-option -g status-left ''",
            "set-option -g status-right ''",
            "set-option -g status-justify left",
            "set-option -g window-status-format ' #I:#W '",
            "set-option -g window-status-current-format ' #I:#W '",
            "set-option -g window-status-current-style 'bold,reverse'",
            "set-option -g allow-rename off",
            "bind-key Up switch-client -p",
            "bind-key Down switch-client -n",
            "bind-key Left previous-window",
            "bind-key Right next-window",
            binding("c", "window", "new"),
            binding("s", "sidebar", "toggle-focus"),
            binding('%', "split", "right"),
            binding('\\\"', "split", "down"),
            *layout_bindings,
            "",
        ])

    def _configure_defaults(self) -> None:
        configured = self.run("show-options", "-sqv", "@workmux-configured")
        if configured != "1":
            self.run("source-file", "-", input=self._default_config())
            self.run("set-option", "-s", "@workmux-configured", "1")
