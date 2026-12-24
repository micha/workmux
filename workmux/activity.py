"""Read-only public activity snapshots, independent of sidebar ownership."""

import hashlib
import json
from pathlib import Path
import re
import sys

from .activity_model import read_activity
from .activity_publish import Process, process_identity
from .core import Tmux, WorkmuxError, _activity_format, _sessions, quote_tmux


VERSION = 2
FRAME_LIMIT = 4 * 1024 * 1024  # Bytes before the terminating LF.
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SESSIONS = "#{session_id}\t#{s/[\t\r\n]/ /:session_name}\t\t#{s/[\t\r\n]/ /:@workmux}\t"
_SERVER = "#{pid}\t#{start_time}\t#{server_sessions}"


def _label(value: str) -> str:
    return _CONTROLS.sub(" ", value)


def _server_incarnation(value: str) -> tuple[str, int, Process | None]:
    fields = value.split("\t")
    if (len(fields) != 2 or not all(re.fullmatch(r"[1-9][0-9]{0,18}", field) for field in fields)
            or int(fields[0]) > (1 << 31) - 1):
        raise WorkmuxError("Cannot identify the selected tmux server incarnation.")
    pid = int(fields[0])
    identity = None
    material = value
    if sys.platform in ("linux", "darwin"):
        identity = process_identity(pid)
        if identity is None:
            raise WorkmuxError("Cannot verify the selected tmux server incarnation.")
        material += "\t" + str(identity.birth)
        if sys.platform == "linux":
            try:
                with Path("/proc/sys/kernel/random/boot_id").open("rb") as stream:
                    boot = stream.read(65).strip()
                if not re.fullmatch(rb"[0-9a-f-]{36}", boot):
                    raise ValueError
            except (OSError, ValueError):
                raise WorkmuxError("Cannot verify the selected tmux server boot identity.") from None
            material += "\t" + boot.decode("ascii")
    # Other Unix systems retain read-only monitoring from tmux's PID/start-time
    # pair. Only Linux/Darwin additionally verify native process birth. Neither
    # path writes metadata or uses mutable socket-file identity.
    opaque = hashlib.sha256(material.encode("ascii")).hexdigest()
    return opaque, pid, identity


def agent_snapshot(tmux: Tmux) -> dict:
    """Read all facts and their shared projection in one bounded tmux queue."""
    reader = Tmux(server=tmux.server, socket=tmux.socket, start_server=False)
    output = reader.read("list-sessions", "-F", "S\t" + _SESSIONS, ";",
                         "if-shell", "-F", "#{server_sessions}",
                         "list-panes -a -F " + quote_tmux("P\t" + _activity_format()), ";",
                         "display-message", "-p", "I\t" + _SERVER)
    sessions, panes, identities = [], [], []
    session_ids, pane_sessions = set(), set()
    for line in output.split("\n"):
        tag, _, row = line.partition("\t")
        if tag == "S":
            fields = row.split("\t")
            if (len(fields) != 5 or not re.fullmatch(r"\$[0-9]{1,19}", fields[0])
                    or fields[0] in session_ids):
                raise WorkmuxError("Cannot decode the selected tmux activity read.")
            session_ids.add(fields[0])
            sessions.append(row)
        elif tag == "P":
            fields = row.split("\t", 17)
            if (len(fields) != 18 or not re.fullmatch(r"\$[0-9]{1,19}", fields[6])
                    or not re.fullmatch(r"@[0-9]{1,19}", fields[7])
                    or not re.fullmatch(r"[0-9]{1,19}", fields[8])
                    or int(fields[8]) > (1 << 63) - 1
                    or not re.fullmatch(r"%[0-9]{1,19}", fields[10])
                    or fields[12] not in ("0", "1")
                    or (fields[14] != "" and (not re.fullmatch(r"[0-9]{1,19}", fields[14])
                                             or int(fields[14]) > (1 << 63) - 1))):
                raise WorkmuxError("Cannot decode the selected tmux activity read.")
            pane_sessions.add(fields[6])
            panes.append(row)
        elif tag == "I":
            identities.append(row)
        else:
            raise WorkmuxError("Cannot decode the selected tmux activity read.")
    if len(identities) != 1:
        raise WorkmuxError("Cannot identify the selected tmux server incarnation.")
    identity_fields = identities[0].split("\t")
    if (len(identity_fields) != 3 or not re.fullmatch(r"[0-9]{1,9}", identity_fields[2])
            or int(identity_fields[2]) != len(sessions) or session_ids != pane_sessions):
        raise WorkmuxError("Incomplete tmux activity read.")
    server_id, server_pid, server_process = _server_incarnation("\t".join(identity_fields[:2]))
    managed = _sessions("\n".join(sessions))
    projection = read_activity("\n".join(panes))
    agents, alerts = [], []
    # Explicit managed-session join, in sidebar name/window/role/priority order.
    # Keep all linked locations and hidden reports; do not reinterpret visibility.
    by_session, alerts_by_session = {}, {}
    for agent in projection.agents:
        by_session.setdefault(agent.session, []).append(agent)
    for alert in projection.alerts:
        alerts_by_session.setdefault(alert.session, []).append(alert)
    for session in managed:
        def location(row):
            return {"session_id": session.id, "session_name": _label(session.name),
                    "window_id": row.id, "window_index": row.index, "window_name": _label(row.name)}

        for agent in by_session.get(session.id, ()):
            report = agent.report
            agents.append({**location(agent),
                           "pane_id": agent.pane, "pane_index": agent.pane_index,
                           "title": _label(agent.title) if agent.title is not None else None,
                           "phase": report.phase if report is not None else "idle",
                           "settlement": report.settlement if report is not None else None,
                           "health": report.health if report is not None else None,
                           "role": agent.role, "team_context": agent.team_context, "state": agent.state})
        for alert in sorted(alerts_by_session.get(session.id, ()), key=lambda row: row.index):
            alerts.append({**location(alert), "visible": alert.visible})
    if server_process is not None and process_identity(server_pid) != server_process:
        raise WorkmuxError("The selected tmux server incarnation changed during the activity read.")
    return {"version": VERSION, "server_id": server_id, "agents": agents, "alerts": alerts}


def encode_snapshot(snapshot: dict) -> bytes:
    """Encode one complete compact v2 frame before any bytes are written."""
    frame = bytearray()
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    try:
        for part in encoder.iterencode(snapshot):
            chunk = part.encode("utf-8")
            if len(frame) + len(chunk) > FRAME_LIMIT:
                raise WorkmuxError("Agent activity frame exceeds the 4 MiB limit.")
            frame.extend(chunk)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise WorkmuxError("Cannot encode agent activity as UTF-8 JSON.") from error
    frame.append(10)
    return bytes(frame)
