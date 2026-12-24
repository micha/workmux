"""Context pressure belongs only to verified live team agent rows."""

import curses
import json
import unittest
from unittest.mock import Mock, patch

from workmux.core import Session, Tmux
from workmux.activity_model import team_context as _team_context
from workmux.sidebar import SidebarRow, draw_row, sidebar_rows


class TeamContextSnapshotTests(unittest.TestCase):
    launch = "a" * 32
    metadata = json.dumps({"panes": ["%3", "%1", "%2"], "team": {
        "id": "b" * 32, "directory": "/jobs", "retain_workers": False}})

    def context(self, percent=65, **fields):
        return json.dumps({"launch": self.launch, "pid": 456, "percent": percent, **fields})

    def row(self, context, *, metadata=None, expected=None, registration=None,
            valid="1", pane="%3", sidebar="", dead="0", report="", flags="*", session="$0"):
        return "\t".join((self.metadata if metadata is None else metadata, "123",
                          self.launch if expected is None else expected,
                          self.launch + ":456" if registration is None else registration,
                          valid, context, session, "@0", "1", flags, pane, sidebar, dead,
                          report, "0", "agent title", "", "team\tname"))

    def snapshot(self, output, identity=(100, "S", 122, 123)):
        with patch.object(Tmux, "run", return_value=output) as run, \
                patch("workmux.teams.process_details", return_value=identity):
            snapshot = Tmux().activity_snapshot()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[:3], ("list-panes", "-a", "-F"))
        self.assertIn("@workmux_team_context", run.call_args.args[3])
        return snapshot

    def test_idle_teams_receive_numeric_utilization_without_window_activity(self):
        for percent in (0, 49.999, 50, 64.999, 65, 100, 125.5):
            with self.subTest(percent=percent):
                snapshot = self.snapshot("1\t\t" + self.row(self.context(percent)))
                [parent] = snapshot.windows
                self.assertEqual((parent.state, parent.pane, parent.team_context), ("idle", None, None))
                self.assertEqual(parent.name, "team\tname")
                [agent] = parent.agents
                self.assertEqual((agent.state, agent.pane, agent.team_context), ("idle", "%3", percent))
                self.assertEqual(snapshot.indicators, {("$0", "@0"): ""})
                rows = sidebar_rows([Session("$0", "project", "/jobs")], snapshot.windows)
                self.assertEqual(rows[1].team_context, percent)
                self.assertIsNone(rows[0].team_context)
                self.assertEqual(rows[1].key, ("$0", "%3"))

    def test_missing_invalid_null_and_stale_values_are_unknown_not_zero(self):
        invalid = ("", "broken", "[]", "null", "1", "true", "{}",
                   self.context(None), self.context(True), self.context("65"),
                   self.context(-1), self.context(float("nan")), self.context(float("inf")),
                   self.context(float("-inf")), self.context(10 ** 400),
                   self.context(launch="c" * 32), self.context(pid=457),
                   self.context(pid="456"), self.context(pid=True))
        for value in invalid:
            with self.subTest(value=value):
                self.assertIsNone(_team_context(value, self.launch, 456))
                [parent] = self.snapshot("1\t\t" + self.row(value)).windows
                self.assertIsNone(parent.agents[0].team_context)
                self.assertEqual(parent.state, "idle")

    def test_context_never_promotes_nonteam_or_stale_membership(self):
        cases = ({"metadata": ""}, {"metadata": "{}"}, {"metadata": "malformed"},
                 {"metadata": self.metadata.replace('"%3"', '"%30"')},
                 {"pane": "%9"}, {"expected": ""}, {"expected": "bad"},
                 {"registration": ""}, {"registration": "c" * 32 + ":456"},
                 {"registration": self.launch + ":457"}, {"valid": "0"})
        for fields in cases:
            with self.subTest(fields=fields):
                [parent] = self.snapshot("1\t\t" + self.row(
                    self.context(), report='{"phase":"working","settlement":null}', **fields)).windows
                self.assertIsNone(parent.team_context)
                self.assertIsNone(parent.agents[0].team_context)
        for fields in ({"sidebar": "1"}, {"dead": "1"}):
            with self.subTest(fields=fields):
                self.assertEqual(self.snapshot("1\t\t" + self.row(self.context(), **fields)).windows, [])
        for identity in ((100, "Z", 122, 123), (100, "X", 122, 123), (100, "S", 122, 999)):
            with self.subTest(identity=identity):
                self.assertEqual(self.snapshot("1\t\t" + self.row(self.context()), identity).windows, [])

    def test_utilization_is_independent_of_passive_state_and_native_alert_clearing(self):
        for state in ("working", "attention", "finished"):
            for flags in ("*", "!"):
                with self.subTest(state=state, flags=flags):
                    report = json.dumps({"phase": "working" if state == "working" else "idle",
                                         "settlement": {"attention": "error", "finished": "completed"}.get(state)})
                    [parent] = self.snapshot("1\t\t" + self.row(self.context(), report=report,
                                                                   flags=flags)).windows
                    expected = state if state == "working" or flags == "!" else "idle"
                    self.assertEqual(parent.agents[0].state, expected)
                    self.assertEqual(parent.agents[0].team_context, 65)
                    self.assertIsNone(parent.team_context)
        [parent] = self.snapshot("1\t\t" + self.row(self.context(), flags="!")).windows
        self.assertEqual((parent.state, parent.agents[0].team_context), ("alert", 65))

    def test_compaction_or_shutdown_clear_and_team_clear_remove_stale_pressure(self):
        for value in (self.context(None), ""):
            with self.subTest(value=value):
                [parent] = self.snapshot("1\t\t" + self.row(value)).windows
                self.assertIsNone(parent.agents[0].team_context)
        # Unsetting assignments hides an idle pane even if its context option remains.
        self.assertEqual(self.snapshot("1\t\t" + self.row(self.context(), metadata="")).windows, [])
        # A committed reset changes launch/PID; the old report cannot decorate it.
        [parent] = self.snapshot("1\t\t" + self.row(self.context(), expected="c" * 32,
                                                     registration="c" * 32 + ":789")).windows
        self.assertIsNone(parent.agents[0].team_context)

    def test_linked_windows_share_registration_probe_and_keep_context(self):
        output = "\n".join("1\t\t" + self.row(self.context(50), session=session)
                           for session in ("$0", "$1"))
        with patch.object(Tmux, "run", return_value=output) as run, \
                patch("workmux.teams.process_details", return_value=(100, "S", 122, 123)) as details:
            snapshot = Tmux().activity_snapshot()
        self.assertEqual([parent.agents[0].team_context for parent in snapshot.windows], [50, 50])
        run.assert_called_once()
        details.assert_called_once_with(456)


class TeamContextRenderTests(unittest.TestCase):
    def screen(self, width=80):
        screen = Mock()
        screen.getmaxyx.return_value = (20, width)
        return screen

    def test_exact_thresholds_use_second_gutter_only_for_agent_rows(self):
        for percent, color in ((None, None), (0, None), (49.999, None),
                               (50, 1024), (64.999, 1024), (65, 512), (100, 512), (120, 512)):
            for state in ("idle", "working", "attention", "finished"):
                with self.subTest(percent=percent, state=state):
                    screen = self.screen()
                    attr = curses.A_REVERSE | curses.A_DIM
                    row = SidebarRow("$0", "@0", "└ ✦ 1.0:! title", state,
                                     pane="%3", prefix="└ ", team_context=percent)
                    draw_row(screen, 2, row, attr, {"alert": 1024, "attention": 512})
                    calls = [call.args for call in screen.addstr.call_args_list]
                    status = {"idle": " ", "working": "♥", "attention": "▲", "finished": "▲"}[state]
                    self.assertEqual(calls[0], (2, 0, status + ("!" if color else " ") + row.text, attr))
                    marks = [call for call in calls if call[1] == 1]
                    self.assertEqual(marks, [(2, 1, "!", curses.A_REVERSE | color)] if color else [])
                    self.assertIn((2, 2, "└", curses.A_REVERSE | curses.A_DIM), calls)

    def test_no_color_fallback_keeps_warning_undimmed_and_selected(self):
        screen = self.screen()
        row = SidebarRow("$0", "@0", "agent", "idle", pane="%3", team_context=65)
        draw_row(screen, 2, row, curses.A_REVERSE | curses.A_DIM, {})
        self.assertIn((2, 1, "!", curses.A_REVERSE), [call.args for call in screen.addstr.call_args_list])

    def test_session_markers_and_nonagent_gutters_are_unaffected(self):
        for marker in ("›", "-"):
            for state, pane in ((None, None), ("alert", None), ("alert", "%3")):
                with self.subTest(marker=marker, state=state, pane=pane):
                    screen = self.screen()
                    row = SidebarRow("$0", None, "session", state, pane=pane, team_context=65)
                    draw_row(screen, 2, row, curses.A_DIM, {"alert": 1024}, session_marker=marker)
                    self.assertEqual(screen.addstr.call_args_list[0].args[2][1], marker)
                    self.assertIn((2, 1, marker, 0), [call.args for call in screen.addstr.call_args_list])

    def test_narrow_truncation_never_overwrites_ellipsis_with_warning(self):
        row = SidebarRow("$0", "@0", "└ ✦ 1.0:agent", "idle", pane="%3", team_context=65)
        for width in range(1, 7):
            with self.subTest(width=width):
                screen = self.screen(width)
                draw_row(screen, 2, row, curses.A_DIM, {"attention": 512})
                calls = [call.args for call in screen.addstr.call_args_list]
                restyled = [call for call in calls if call[1] == 1]
                self.assertEqual(bool(restyled), width >= 4)
                if calls and width < 4:
                    self.assertNotIn("!", calls[0][2])


if __name__ == "__main__":
    unittest.main()
