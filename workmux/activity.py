"""Read-only public agent activity snapshots, independent of sidebar ownership."""

import json
import re

from .core import Tmux, WorkmuxError, _activity_format, _attention_windows, _sessions


FRAME_LIMIT = 4 * 1024 * 1024  # Bytes before the terminating LF.
# Match the sidebar's literal labels, without importing terminal/UI machinery.
_CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# Supply the existing session parser's unused directory/depth fields as blanks.
# Delimiter controls must be removed in tmux before splitting the records.
_SESSIONS = "#{session_id}\t#{s/[\t\r\n]/ /:session_name}\t\t#{@workmux}\t"


def _label(value: str) -> str:
    return _CONTROLS.sub(" ", value)


def agent_snapshot(tmux: Tmux) -> dict:
    """Mirror visible agent locations with one strict, bounded read-only queue."""
    reader = Tmux(server=tmux.server, socket=tmux.socket, start_server=False)
    output = reader.read("list-sessions", "-F", "S\t" + _SESSIONS, ";",
                         "list-panes", "-a", "-F", "P\t" + _activity_format())
    sessions, panes = [], []
    for line in output.split("\n"):
        tag, _, row = line.partition("\t")
        if tag == "S":
            sessions.append(row)
        elif tag == "P":
            panes.append(row)
    managed = _sessions("\n".join(sessions))
    windows = _attention_windows("\n".join(panes))
    children = {}
    for window in windows:
        children.setdefault(window.session, []).append(window)
    agents = []
    has_native_alerts = False
    seen = set()
    # Sessions, windows and agents follow the sidebar's existing ordering. The
    # explicit join is essential: the activity parser also sees unmanaged panes.
    for session in managed:
        for window in children.get(session.id, ()):
            # The sidebar renders an amber/yellow triangle for unclassified
            # native alerts, including alongside otherwise idle team members.
            has_native_alerts |= window.state == "alert"
            for agent in window.agents:
                location = (session.id, window.id, agent.pane)
                if location in seen:
                    continue
                seen.add(location)
                agents.append({
                    "session_id": session.id,
                    "session_name": _label(session.name),
                    "window_id": window.id,
                    "window_index": window.index,
                    "window_name": _label(window.name),
                    "pane_id": agent.pane,
                    "pane_index": agent.pane_index,
                    "title": _label(agent.title) if agent.title is not None else None,
                    "state": agent.state,
                    "team_context": agent.team_context,
                })
    return {"version": 1, "has_native_alerts": has_native_alerts, "agents": agents}


def encode_snapshot(snapshot: dict) -> bytes:
    """Encode a complete compact v1 frame, checking its size before any write."""
    frame = bytearray()
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    try:
        for part in encoder.iterencode(snapshot):
            chunk = part.encode("utf-8")
            if len(frame) + len(chunk) > FRAME_LIMIT:
                raise WorkmuxError("Agent activity frame exceeds the 4 MiB limit.")
            frame.extend(chunk)
    except (UnicodeError, ValueError) as error:
        raise WorkmuxError("Cannot encode agent activity as UTF-8 JSON.") from error
    frame.append(10)
    return bytes(frame)
