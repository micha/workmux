"""Small, replicated session picker. tmux owns the actual terminals."""

import curses
from dataclasses import dataclass
from math import ceil, floor
from pathlib import Path
import re
import time
from unicodedata import category, east_asian_width

from .core import AgentActivity, Session, Tmux, Window, WorkmuxError
from .git_status import GitStatus
from .sidebar_state import SidebarState
from .status import WindowIndicators


AGENT_ROW_STATES = ("idle", "working", "attention", "finished")
SNAPSHOT_INTERVAL = 0.4
HEART_PERIOD_SECONDS = 1.0
HEART_TRANSITIONS = ((0.7, True), (0.8, False), (0.9, True))  # End offset, resting.
WHEEL_SCROLL_ROWS = 3
SIDEBAR_INDICATORS = {"working": "♥", "attention": "▲", "finished": "▲", "alert": "▲"}
GIT_DIVERGENCE = {"ahead": "↑", "behind": "↓", "diverged": "↕"}
AMBER_256 = 214
STATUS_FOREGROUNDS = {
    "working": curses.COLOR_RED,
    "attention": curses.COLOR_RED,
    "finished": curses.COLOR_GREEN,
    "alert": curses.COLOR_YELLOW,
    "git-clean": curses.COLOR_BLUE,
    "git-dirty": curses.COLOR_YELLOW,  # Fallback for terminals without 256 colors.
    "git-conflict": curses.COLOR_RED,
}


@dataclass(frozen=True)
class SidebarRow:
    session: str
    window: str | None
    text: str
    state: str | None = None
    git_status: GitStatus | None = None
    directory: str | None = None
    pane: str | None = None
    prefix: str = ""
    header: bool = False
    spacer: bool = False
    team_context: float | None = None

    @property
    def selectable(self) -> bool:
        return not self.header and not self.spacer

    @property
    def key(self) -> tuple[str, str | None]:
        if self.spacer:
            return f"spacer:{self.session}", None
        if self.header:
            return f"group:{self.session}", None
        return self.session, ("checkout:" + self.directory if self.directory is not None
                              else self.pane or self.window)


def _label(text: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", text)


def _window_label(window: Window) -> str:
    number = str(window.index)
    if window.pane is not None and window.pane_index is not None:
        number += f".{window.pane_index}"
    icon = "✦ " if window.state in AGENT_ROW_STATES else ""
    return f"{icon}{number}:{_label(window.title or window.name)}"


def _git_indicator(states: tuple[str, ...]) -> tuple[str, str]:
    health = "conflict" if "conflict" in states else "dirty" if "dirty" in states else "clean"
    symbol = next((GIT_DIVERGENCE[state] for state in states if state in GIT_DIVERGENCE), "")
    return symbol or ("~" if health != "clean" else ""), f"git-{health}"


def sidebar_rows(sessions: list[Session], windows: list[Window],
                 git_statuses: dict[str, GitStatus | None] | None = None,
                 checkouts: dict[str, tuple[str, ...]] | None = None,
                 checkout_windows: dict[tuple[str, str], str] | None = None) -> list[SidebarRow]:
    """Stable-ID tree of sessions, checkouts, visible agents, and native alerts."""
    git_statuses, checkouts, checkout_windows = git_statuses or {}, checkouts or {}, checkout_windows or {}
    children = {}
    for window in windows:
        if window.agents or window.state in SIDEBAR_INDICATORS:
            children.setdefault(window.session, []).append(window)
    names = []
    for session in sessions:
        group, separator, name = session.name.partition("/")
        names.append((group, name) if group and separator and name else ("", session.name))
    rows = []
    for index, session in enumerate(sessions):
        group, name = names[index]
        if index > 0 and group != names[index - 1][0]:
            rows.append(SidebarRow(session.id, None, "", spacer=True))
        if group and (index == 0 or names[index - 1][0] != group):
            rows.append(SidebarRow(session.id, None, _label(group), header=True))
        continues = bool(group and index + 1 < len(sessions) and names[index + 1][0] == group)
        prefix = ("├ " if continues else "└ ") if group else ""
        rows.append(SidebarRow(session.id, None, f"{prefix}{index + 1}:{_label(name)}",
                               git_status=git_statuses.get(session.id), prefix=prefix))
        child_prefix = ("│ " if continues else "  ") if group else ""
        directories = tuple(sorted(set(checkouts.get(session.id, ()))))
        entries = []
        for window in sorted(children.get(session.id, []), key=lambda window: window.index):
            entries.extend(window.agents or (window,))
            if window.agents and window.state == "alert":
                entries.append(window)  # Idle team panes must not hide an unrelated native alert.
        total = len(directories) + len(entries)
        for index, directory in enumerate(directories):
            last = index == total - 1
            branch = "└" if last else "├"
            name = Path(directory).name
            window = checkout_windows.get((session.id, directory))
            prefix = f"{child_prefix}{branch} "
            rows.append(SidebarRow(session.id, window, f"{prefix}⎇ {_label(name)}",
                                   git_status=git_statuses.get(directory), directory=directory, prefix=prefix))
        for index, window in enumerate(entries):
            branch = "└" if index == len(entries) - 1 else "├"
            prefix = f"{child_prefix}{branch} "
            text = f"{prefix}{_window_label(window)}"
            rows.append(SidebarRow(session.id, window.id, text, window.state, pane=window.pane, prefix=prefix,
                                   team_context=window.team_context if isinstance(window, AgentActivity) else None))
    return rows


def visible_offset(index: int, offset: int, rows: int) -> int:
    """Keep the selected item visible in a scrolling list."""
    if index < offset:
        return index
    if index >= offset + rows:
        return max(0, index - rows + 1)
    return offset


def scroll_offset(offset: int, delta: int, total: int, rows: int) -> int:
    """Clamp the viewport, including after resize or removal of tree rows."""
    return min(max(0, offset + delta), max(0, total - rows))


def mouse_wheel_delta(buttons: int) -> int:
    """Older curses builds may not expose the wheel-down button."""
    if buttons & getattr(curses, "BUTTON4_PRESSED", 0):
        return -WHEEL_SCROLL_ROWS
    if buttons & getattr(curses, "BUTTON5_PRESSED", 0):
        return WHEEL_SCROLL_ROWS
    return 0


def status_attributes() -> dict[str, int]:
    """Initialize symbol colors, falling back to an uncolored sidebar."""
    try:
        if not curses.has_colors():
            return {}
        curses.start_color()
        curses.use_default_colors()
        attributes = {}
        for pair, (state, foreground) in enumerate(STATUS_FOREGROUNDS.items(), 1):
            if foreground == curses.COLOR_YELLOW and curses.COLORS >= 256:
                foreground = AMBER_256
            curses.init_pair(pair, foreground, -1)
            attributes[state] = curses.color_pair(pair)
        return attributes
    except curses.error:
        return {}


def _italic_attribute() -> int:
    """Use italics only when both curses and the pane's terminfo support them."""
    italic = getattr(curses, "A_ITALIC", 0)
    return italic & curses.termattrs() if italic else 0


def _ellipsize(text: str, width: int) -> str:
    """Fit text by terminal columns, keeping combining marks with the prefix."""
    used = prefix = 0
    for index, char in enumerate(text):
        if category(char) not in ("Mn", "Me", "Cf"):
            used += 2 if east_asian_width(char) in ("W", "F") else 1
        if used > width:
            return text[:prefix] + "…"
        if used < width:  # Reserve a cell for the ellipsis in case of overflow.
            prefix = index + 1
    return text


def draw_text(screen, row: int, text: str, attribute: int = 0, *, x: int = 0) -> str:
    """Draw one line and return the text that was drawn."""
    height, width = screen.getmaxyx()
    available = width - x - 1  # Leave the last column free to avoid wrapping.
    if not 0 <= row < height or x < 0 or available < 1:
        return ""
    text = _ellipsize(_label(text), available)
    try:
        screen.addstr(row, x, text, attribute)
    except curses.error:
        return ""
    return text


def _heart_pulse(now: float) -> tuple[bool, float]:
    """Return whether the heart is between beats and when it next changes."""
    start = floor(now / HEART_PERIOD_SECONDS) * HEART_PERIOD_SECONDS
    for end, resting in HEART_TRANSITIONS:
        deadline = start + end
        if now < deadline:
            return resting, deadline
    return False, start + HEART_PERIOD_SECONDS


def _git_head_suffix(head: str, width: int, *, italic: bool) -> str:
    """Fit the branch or short commit ID into the remaining columns, or omit it."""
    before, after = (" ", "") if italic else (" (", ")")
    available = width - len(before) - len(after)
    if available < 1:
        return ""
    head = _label(head)
    fitted = _ellipsize(head, available)
    return "" if fitted == "…" and fitted != head else f"{before}{fitted}{after}"


def draw_row(screen, position: int, row: SidebarRow, attribute: int,
             colors: dict[str, int], *, session_marker: str = " ", working_resting: bool = False,
             branch_italic: int = 0) -> None:
    """Draw labels, status, and navigation marks with their own attributes."""
    if row.spacer:
        return
    if row.header:
        draw_text(screen, position, f"  {row.text}", curses.A_DIM)
        return
    state = row.state or ""
    indicator = SIDEBAR_INDICATORS.get(state, "")
    color = state
    if not indicator and row.git_status:
        indicator, color = _git_indicator(row.git_status.states)
    context_color = ""
    if row.pane is not None and state in AGENT_ROW_STATES and row.team_context is not None:
        context_color = "attention" if row.team_context >= 65 else "alert" if row.team_context >= 50 else ""
    marker = "!" if context_color else session_marker
    label = f"{indicator or ' '}{marker}{row.text}"
    drawn = draw_text(screen, position, label, attribute)
    if drawn == label and row.git_status and row.git_status.head:
        y, x = screen.getyx()  # curses measures the name's width, including wide and combining characters.
        if y == position:
            _, width = screen.getmaxyx()
            suffix = _git_head_suffix(row.git_status.head, width - x - 1, italic=bool(branch_italic))
            if suffix:
                try:
                    screen.addstr(y, x, suffix, (attribute & ~curses.A_BOLD) | curses.A_DIM | branch_italic)
                except curses.error:
                    pass
    # Restyle surviving marks without overwriting the ellipsis in very narrow panes.
    if context_color and drawn[1:2] == "!":
        draw_text(screen, position, "!", (attribute & ~curses.A_DIM) | colors.get(context_color, 0), x=1)
    elif session_marker != " " and drawn[1:2] == session_marker and attribute & curses.A_DIM:
        draw_text(screen, position, session_marker, attribute & ~curses.A_DIM, x=1)
    for index, guide in enumerate(row.prefix):
        column = index + 2
        if guide in ("│", "├", "└") and drawn[column:column + 1] == guide:
            draw_text(screen, position, guide, (attribute & curses.A_REVERSE) | curses.A_DIM,
                      x=column)
    if indicator and drawn[:1] == indicator:
        gutter = (attribute & ~curses.A_DIM) | colors.get(color, 0)
        if state == "working":
            gutter &= ~curses.A_BOLD
            if working_resting:
                gutter |= curses.A_DIM
        draw_text(screen, position, indicator, gutter)


def run_sidebar(tmux: Tmux, pane_id: str) -> None:
    state = SidebarState(tmux)
    indicators = WindowIndicators(pane_id)

    def loop(screen):
        screen.keypad(True)
        try:
            curses.curs_set(0)
        except curses.error:
            pass  # Cursor visibility is optional on some terminals.
        curses.mousemask(curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED |
                         getattr(curses, "BUTTON4_PRESSED", 0) |
                         getattr(curses, "BUTTON5_PRESSED", 0))
        colors = status_attributes()
        branch_italic = _italic_attribute()
        selected_key = None
        offset = 0
        follow_selection = True
        message = ""
        pane = None
        snapshot = row_inputs = None
        rows = []
        keys = []
        indexes = {}
        displayed = None
        pane_error = snapshot_error = ""
        next_pane = next_snapshot = 0.0
        while True:
            now = time.monotonic()
            previous_pane = pane
            rows_changed = False
            if now >= next_pane:
                try:
                    pane = tmux.repair_width(pane_id)
                    if pane.sidebar and pane.window_panes == 1:
                        tmux.close_empty_window(pane)
                    pane_error = ""
                except WorkmuxError as error:
                    pane_error = str(error)
                next_pane = time.monotonic() + SNAPSHOT_INTERVAL
            if now >= next_snapshot:
                try:
                    updated = state.snapshot()
                    if updated is not snapshot:
                        snapshot = updated
                        indicators.update(snapshot.activity)
                        inputs = (snapshot.sessions, snapshot.activity.windows, snapshot.git_statuses,
                                  snapshot.checkouts, snapshot.checkout_windows)
                        if inputs != row_inputs:
                            row_inputs = inputs
                            new_rows = sidebar_rows(*inputs)
                            if new_rows != rows:
                                rows = new_rows
                                keys = [row.key for row in rows if row.selectable]
                                indexes = {row.key: index for index, row in enumerate(rows) if row.selectable}
                                rows_changed = True
                    snapshot_error = ""
                except WorkmuxError as error:
                    snapshot_error = str(error)
                next_snapshot = time.monotonic() + SNAPSHOT_INTERVAL
            now = time.monotonic()
            deadline = min(next_pane, next_snapshot)
            height, width = screen.getmaxyx()
            error = pane_error or snapshot_error
            if error or pane is None:
                view = (height, width, error)
                if view != displayed:
                    screen.erase()
                    draw_text(screen, 1, error)
                    screen.refresh()
                    displayed = view
                screen.timeout(max(1, ceil((deadline - now) * 1000)))
                if screen.getch() == curses.KEY_RESIZE:
                    displayed = None
                    next_pane = 0.0
                continue
            indicators.publish(tmux)

            if selected_key not in indexes or (not pane.active and (pane != previous_pane or rows_changed)):
                current = next((row.key for row in rows
                                if row.selectable and row.session == pane.session and row.window == pane.window
                                and row.directory is None), (pane.session, pane.window))
                checkout = next((row.key for row in rows
                                 if row.directory and row.session == pane.session and row.window == pane.window), None)
                parent = (pane.session, None)
                new_selection = (current if current in indexes else checkout if checkout in indexes else
                                 parent if parent in indexes else (keys[0] if keys else None))
                if new_selection != selected_key:
                    follow_selection = True
                selected_key = new_selection
            index = indexes.get(selected_key, 0)
            visible_rows = max(1, height - 4)
            offset = scroll_offset(offset, 0, len(rows), visible_rows)
            if follow_selection:
                offset = visible_offset(index, offset, visible_rows)
                if visible_rows > 1 and index > 0 and rows[index - 1].header:
                    offset = min(offset, index - 1)
            visible = rows[offset:offset + visible_rows]
            working_resting = False
            if any(row.state == "working" for row in visible):
                working_resting, next_beat = _heart_pulse(now)
                deadline = min(deadline, next_beat)
            highlight = selected_key if pane.active else None
            previous_session = snapshot.previous_sessions.get(pane.session)
            view = (height, width, pane.session, pane.window, previous_session, highlight, message, visible,
                    working_resting)
            if view != displayed:
                screen.erase()
                for position, row in enumerate(visible):
                    session_row = row.selectable and row.window is None and row.directory is None
                    current = row.session == pane.session and (session_row or row.window == pane.window)
                    attribute = curses.A_REVERSE if row.key == highlight else 0
                    if row.spacer:
                        attribute = 0
                    elif row.header:
                        attribute = curses.A_DIM
                    elif row.state == "idle" or row.session != pane.session:
                        attribute |= curses.A_DIM
                    elif current or row.state in ("attention", "alert"):
                        attribute |= curses.A_BOLD
                    marker = " "
                    if session_row:
                        marker = "›" if current else "-" if row.session == previous_session else " "
                    draw_row(screen, position + 1, row, attribute, colors, session_marker=marker,
                             working_resting=working_resting, branch_italic=branch_italic)
                if message:
                    draw_text(screen, height - 2, message, curses.A_DIM)
                screen.refresh()
                displayed = view
            screen.timeout(max(1, ceil((deadline - time.monotonic()) * 1000)))
            key = screen.getch()
            destination = None
            if key in (curses.KEY_UP, ord("k")) and keys:
                selected_key = keys[(keys.index(selected_key) - 1) % len(keys)]
                follow_selection = True
            elif key in (curses.KEY_DOWN, ord("j")) and keys:
                selected_key = keys[(keys.index(selected_key) + 1) % len(keys)]
                follow_selection = True
            elif key == curses.KEY_RESIZE:
                displayed = None
                next_pane = 0.0
            elif key in (10, 13, curses.KEY_ENTER) and rows:
                destination = rows[index]
                follow_selection = True
            elif key == curses.KEY_MOUSE:
                try:
                    _, x, y, _, buttons = curses.getmouse()
                except curses.error:
                    continue  # A mouse event may disappear during a resize.
                delta = mouse_wheel_delta(buttons)
                clicked = y - 1 + offset
                if 0 <= x < width and 0 <= y < height and delta:
                    offset = scroll_offset(offset, delta, len(rows), visible_rows)
                    follow_selection = False
                elif 0 <= x < width and 1 <= y < 1 + visible_rows and 0 <= clicked < len(rows) and buttons & (
                    curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED
                ) and rows[clicked].selectable:
                    destination = rows[clicked]
                    selected_key = destination.key
                    follow_selection = True
            try:
                if destination:
                    if destination.directory is not None:
                        tmux.select_checkout(destination.session, destination.directory, pane_id)
                    elif destination.window is None:
                        tmux.select_session(destination.session, pane_id)
                    else:
                        if destination.pane:
                            tmux.select_window(destination.session, destination.window, pane_id,
                                               destination_pane=destination.pane)
                        else:
                            tmux.select_window(destination.session, destination.window, pane_id)
                    message = ""
                    next_pane = 0.0
                elif key in (27, ord("q")):
                    # Input may arrive immediately after focus enters the sidebar,
                    # before the scheduled local pane snapshot has observed it.
                    focused = tmux.pane(pane_id)
                    if focused.sidebar and focused.active:
                        tmux.toggle_sidebar(pane_id)
                        next_pane = 0.0
            except WorkmuxError as error:
                message = str(error)
                next_pane = 0.0

    try:
        curses.wrapper(loop)
    finally:
        state.close()
