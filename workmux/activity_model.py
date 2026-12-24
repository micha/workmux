"""Agent facts and the single host-side activity projection."""

from dataclasses import dataclass, replace
import json
import math
import os
import re


AGENT_VALUES = ("idle", "working", "waiting", "completed", "error", "interrupted")
PRIORITY = {None: -1, "idle": 0, "finished": 1, "working": 2, "attention": 3}


@dataclass(frozen=True)
class PaneReport:
    phase: str
    settlement: str | None = None
    health: str = "manual"
    roots: tuple[str | None, ...] = ()


@dataclass(frozen=True)
class AgentActivity:
    session: str
    id: str
    index: int
    name: str
    pane: str
    report: PaneReport | None = None
    role: str | None = None
    state: str | None = None
    title: str | None = None
    pane_index: int | None = None
    team_context: float | None = None

    @property
    def roots(self) -> tuple[str | None, ...]:
        return self.report.roots if self.report is not None else ()


@dataclass(frozen=True)
class WindowAlert:
    session: str
    id: str
    index: int
    name: str
    visible: bool = True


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
    agents: tuple[AgentActivity, ...] = ()
    team_context: float | None = None


@dataclass(frozen=True)
class ActivityProjection:
    agents: list[AgentActivity]
    alerts: list[WindowAlert]
    windows: list[Window]


def project_activity(agents: list[AgentActivity], alerts: list[WindowAlert]) -> ActivityProjection:
    """Project facts once, retaining hidden reports and masked native alerts."""
    pending = {(alert.session, alert.id) for alert in alerts}
    projected = []
    for agent in agents:
        report = agent.report
        state = None
        if report is not None and report.health != "stale":
            if report.phase == "working":
                state = "working"
            elif report.phase == "waiting":
                state = "attention"
            elif report.settlement is not None and (agent.session, agent.id) in pending:
                state = "finished" if report.settlement == "completed" else "attention"
        if state is None and agent.role is not None:
            state = "idle"
        projected.append(replace(agent, state=state))

    winners = {}
    for agent in projected:
        key = (agent.session, agent.id)
        if key not in winners or PRIORITY[agent.state] > PRIORITY[winners[key].state]:
            winners[key] = agent
    roles = {"lead": 0, "teammate1": 1, "teammate2": 2}
    projected.sort(key=lambda agent: (agent.session, agent.index,
                   (0, roles[agent.role]) if agent.role is not None else (1, -PRIORITY[agent.state])))
    children: dict[tuple[str, str], list[AgentActivity]] = {}
    for agent in projected:
        children.setdefault((agent.session, agent.id), []).append(agent)
    visible_alerts = [replace(alert, visible=not any(PRIORITY[agent.state] > 0
                      for agent in children.get((alert.session, alert.id), ()))) for alert in alerts]
    alert_by_location = {(alert.session, alert.id): alert for alert in visible_alerts}
    locations = dict.fromkeys([*children, *alert_by_location])
    windows = []
    for key in locations:
        members = children.get(key, [])
        visible = tuple(agent for agent in members if agent.state is not None)
        alert = alert_by_location.get(key)
        if not visible and alert is None:
            continue
        location = members[0] if members else alert
        winner = winners.get(key)
        active = winner is not None and PRIORITY[winner.state] > 0
        roots = tuple(dict.fromkeys(root for agent in members for root in agent.roots))
        windows.append(Window(*key, location.index, location.name,
                       winner.state if active else "alert" if alert else "idle",
                       winner.pane if active else None,
                       roots if any(root is not None for root in roots) else (),
                       winner.title if active else None,
                       winner.pane_index if active else None, visible))
    windows.sort(key=lambda window: (window.session, window.index))
    return ActivityProjection(projected, visible_alerts, windows)


def parse_report(value: str, alive: dict[int, bool]) -> PaneReport | None:
    try:
        report = json.loads(value)
    except (ValueError, TypeError):
        return None
    if not isinstance(report, dict):
        return None
    phase, settlement = report.get("phase"), report.get("settlement")
    if (phase not in ("working", "waiting", "idle") or "settlement" not in report
            or settlement not in (None, "completed", "error", "interrupted")
            or (phase != "idle" and settlement is not None)):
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
    roots = report.get("roots", [])
    if not isinstance(roots, list):
        roots = []
    roots = tuple(dict.fromkeys(root if isinstance(root, str) and os.path.isabs(root) else None
                               for root in roots))
    return PaneReport(phase, settlement, roots=roots)


def team_context(value: str, launch: str, pid: int) -> float | None:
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


def agent_title(pane_index: str, title: str, border: str) -> str | None:
    stock = f'{pane_index}#[default] "{title}"'
    base = border.strip().removeprefix("#[reverse]")
    if base == stock or base.startswith(stock + "#[align=right]#[range=control|"):
        return title.strip() or None
    plain = re.sub(r"##|#\[[^\]]*\]", lambda match: "#" if match[0] == "##" else "", border)
    return plain.strip() or title.strip() or None


def read_activity(output: str) -> ActivityProjection:
    """Parse one batched pane read, reusing portable team verification."""
    from .core import WorkmuxError
    from .teams import _ID, _Slot, _decode_team

    agents, alerts = [], {}
    alive, assignments, registrations = {}, {}, {}
    seen = set()
    for line in output.split("\n"):
        fields = line.split("\t", 17)
        if len(fields) != 18:
            continue
        metadata, leader, expected, registration, valid, context = fields[:6]
        session, window, index, flags, pane, sidebar, dead, raw, pane_index, title, border, name = fields[6:]
        try:
            index = int(index)
        except ValueError:
            continue
        key = (session, window)
        if any(flag in flags for flag in "!#~"):
            alerts.setdefault(key, WindowAlert(session, window, index, name))
        if sidebar == "1" or dead == "1" or (*key, pane) in seen:
            continue
        seen.add((*key, pane))
        report = parse_report(raw, alive)
        role, percent = None, None
        if valid == "1" and re.fullmatch(_ID, expected):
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
                    role = ("lead", "teammate1", "teammate2")[assignments[metadata].index(pane)]
                    percent = team_context(context, expected, registrations[identity])
        if report is None and role is None:
            continue
        if report is not None and report.phase == "idle" and report.settlement is None and role is None:
            continue
        agents.append(AgentActivity(session, window, index, name, pane, report, role,
                      title=agent_title(pane_index, title, border),
                      pane_index=int(pane_index) if pane_index.isdecimal() else None,
                      team_context=percent))
    return project_activity(agents, list(alerts.values()))
