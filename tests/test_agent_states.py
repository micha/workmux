import curses
import io
import json
import os
import unittest
from unittest.mock import Mock, patch

from workmux.cli import main
from workmux.core import Pane, Window, Tmux, WorkmuxError, Session
from workmux.activity_model import PaneReport, parse_report
from workmux.sidebar import SidebarRow, draw_row, sidebar_rows, status_attributes


def report_value(value, **fields):
    return {"phase": value if value in ("working", "waiting") else "idle",
            "settlement": {"finished": "completed", "attention": "error"}.get(value), **fields}


def activity_rows(output):
    return "\n".join("\t" * 6 + line for line in output.split("\n"))


class AgentStateTests(unittest.TestCase):
    def test_complete_reports_and_cached_manual_process_lifetime(self):
        self.assertEqual(parse_report('{"phase":"working","settlement":null}', {}), PaneReport("working"))
        with patch("workmux.activity_model.os.kill") as kill:
            cache = {}
            report = json.dumps(report_value("waiting", pid=123))
            self.assertEqual(parse_report(report, cache), PaneReport("waiting"))
            self.assertEqual(parse_report(report, cache), PaneReport("waiting"))
            kill.assert_called_once_with(123, 0)
        with patch("workmux.activity_model.os.kill", side_effect=ProcessLookupError):
            self.assertIsNone(parse_report(report, {}))

    def test_malformed_and_superseded_reports_are_ignored(self):
        for value in ("", "broken", "[]", "null", "1", '{"state":"working"}',
                      '{"phase":"working"}', '{"phase":"working","settlement":"completed"}',
                      '{"phase":"unknown","settlement":null}',
                      '{"phase":"working","settlement":null,"pid":true}'):
            with self.subTest(value=value):
                self.assertIsNone(parse_report(value, {}))

    def test_waiting_selected_window_visible_and_sidebar_target_is_stable(self):
        report = json.dumps(report_value("waiting"))
        output = activity_rows(f'$0\t@0\t2\t*\t%7\t\t0\t{report}\t3\tquestion\t\twork')
        with patch.object(Tmux, "run", return_value=output) as run:
            [window] = Tmux().attention_windows()
        self.assertEqual((window.state, window.pane), ("attention", "%7"))
        self.assertEqual([(a.pane, a.state) for a in window.agents], [("%7", "attention")])
        rows = sidebar_rows([Session("$0", "group", "/tmp")], [window])
        self.assertEqual(rows[1].key, ("$0", "%7"))
        self.assertTrue(rows[1].text.endswith("2.3:question"))
        run.assert_called_once()

    def test_native_alert_does_not_use_unreported_pane_title(self):
        with patch.object(Tmux, "run", return_value=activity_rows(
                '$0\t@0\t1\t!\t%0\t\t0\t\t\tprivate title\t\twork')):
            self.assertEqual(Tmux().attention_windows(), [Window("$0", "@0", 1, "work", "alert")])

    def test_manual_state_is_complete_and_idle_clears(self):
        pane = Pane("%4", "$0", "@0", False, True, 95, 120, False, "/tmp")
        with patch.object(Tmux, "pane", return_value=pane), patch.object(Tmux, "run") as run:
            Tmux().report_agent_state("%4", "completed", root=["/job/api", "/job/api"])
            self.assertEqual(json.loads(run.call_args.args[5]),
                             {"phase": "idle", "settlement": "completed", "roots": ["/job/api"]})
            Tmux().report_agent_state("%4", "idle")
            self.assertEqual(run.call_args.args, ("set-option", "-pu", "-t", "%4", "@workmux-agent"))

    def test_cli_passes_manual_value_and_requires_content_target(self):
        with patch("workmux.cli.Tmux") as tmux:
            self.assertEqual(main(["agent", "state", "waiting", "--pane", "%4", "--pid", "123"]), 0)
            tmux.return_value.report_agent_state.assert_called_once_with("%4", "waiting", 123, None)
        with patch.dict(os.environ, {}, clear=True), patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(main(["agent", "state", "idle"]), 1)
            self.assertIn("--pane", stderr.getvalue())


class IdleTeamSnapshotTests(unittest.TestCase):
    panes = ("%3", "%1", "%2")
    launch = "a" * 32
    metadata = json.dumps({"panes": panes, "team": {
        "id": "b" * 32, "directory": "/jobs", "retain_workers": False}})

    def row(self, pane, *, report="", metadata=None, leader="123", expected=None,
            registration=None, valid="1", sidebar="", dead="0", flags="*", session="$0"):
        return "\t".join((self.metadata if metadata is None else metadata, leader,
                          self.launch if expected is None else expected,
                          self.launch + ":456" if registration is None else registration,
                          valid, "", session, "@0", "1", flags, pane, sidebar, dead, report,
                          pane[1:], "title " + pane, " #[bold]border " + pane + "#[default] ", "team"))

    def snapshot(self, output, identity=(100, "S", 122, 123)):
        with patch.object(Tmux, "run", return_value=output) as run, \
                patch("workmux.teams.process_details", return_value=identity):
            windows = Tmux().attention_windows()
        run.assert_called_once()
        return windows

    def test_registered_team_is_visible_before_any_activity_report_in_role_order(self):
        [parent] = self.snapshot("\n".join(self.row(pane) for pane in reversed(self.panes)))
        self.assertEqual((parent.state, parent.pane, parent.title), ("idle", None, None))
        self.assertEqual([(agent.pane, agent.state, agent.title) for agent in parent.agents],
                         [(pane, "idle", "border " + pane) for pane in self.panes])
        self.assertTrue(all(agent.roots == () for agent in parent.agents))

    def test_role_order_does_not_change_active_priority_or_ordinary_agent_order(self):
        lines = [self.row(pane, flags="!", report=json.dumps(report_value(state)))
                 for pane, state in zip(self.panes, ("working", "finished", "attention"))]
        lines.extend(self.row(pane, flags="!", report=json.dumps(report_value(state)))
                     for pane, state in (("%8", "working"), ("%9", "attention"), ("%7", "finished")))
        [parent] = self.snapshot("\n".join(reversed(lines)))
        self.assertEqual((parent.state, parent.pane), ("attention", "%9"))
        self.assertEqual([agent.pane for agent in parent.agents], [*self.panes, "%9", "%8", "%7"])
        self.assertEqual([agent.state for agent in parent.agents],
                         ["working", "finished", "attention", "attention", "working", "finished"])

    def test_cleared_passive_reports_return_team_members_to_idle(self):
        for state in ("attention", "finished"):
            with self.subTest(state=state):
                report = json.dumps(report_value(state))
                [before] = self.snapshot(self.row("%3", report=report, flags="!"))
                [after] = self.snapshot(self.row("%3", report=report))
                self.assertEqual((before.state, before.agents[0].state), (state, state))
                self.assertEqual((after.state, after.pane, after.agents[0].state), ("idle", None, "idle"))
                self.assertEqual(before.agents[0].pane, after.agents[0].pane)

    def test_idle_member_does_not_mask_unclassified_native_alert(self):
        [parent] = self.snapshot(self.row("%3", flags="!"))
        self.assertEqual((parent.state, parent.pane), ("alert", None))
        self.assertEqual([(agent.pane, agent.state) for agent in parent.agents], [("%3", "idle")])

    def test_unregistered_invalid_stale_and_unassigned_idle_panes_are_hidden(self):
        cases = ({"metadata": ""}, {"metadata": "not JSON"}, {"metadata": "{}"},
                 {"metadata": self.metadata.replace('"%3"', '"%30"')},
                 {"valid": "0"}, {"expected": ""}, {"expected": "bad"},
                 {"registration": ""}, {"registration": "bad"},
                 {"registration": "c" * 32 + ":456"}, {"registration": self.launch + ":0"},
                 {"registration": self.launch + ":true"}, {"leader": "bad"},
                 {"sidebar": "1"}, {"dead": "1"})
        for fields in cases:
            with self.subTest(fields=fields):
                self.assertEqual(self.snapshot(self.row("%3", **fields)), [])
        for identity in ((100, "Z", 122, 123), (100, "X", 122, 123), (100, "S", 122, 999)):
            with self.subTest(identity=identity):
                self.assertEqual(self.snapshot(self.row("%3"), identity=identity), [])
        with patch.object(Tmux, "run", return_value=self.row("%3")), \
                patch("workmux.teams.process_details", return_value=None), \
                patch("workmux.teams.os.getsid", side_effect=ProcessLookupError):
            self.assertEqual(Tmux().attention_windows(), [])

    def test_linked_window_registration_probe_is_cached_and_portable(self):
        output = self.row("%3") + "\n" + self.row("%3", session="$1")
        with patch.object(Tmux, "run", return_value=output) as run, \
                patch("workmux.teams.sys.platform", "darwin"), \
                patch("workmux.teams.process_details") as details, \
                patch("workmux.teams.os.getsid", return_value=123) as getsid:
            windows = Tmux().attention_windows()
        self.assertEqual([window.session for window in windows], ["$0", "$1"])
        run.assert_called_once()
        details.assert_not_called()
        getsid.assert_called_once_with(456)


class SidebarTreeTests(unittest.TestCase):
    def test_status_colors_on_basic_and_256_color_terminals(self):
        for count, amber in ((8, curses.COLOR_YELLOW), (256, 214)):
            with self.subTest(count=count), \
                    patch("workmux.sidebar.curses.has_colors", return_value=True), \
                    patch("workmux.sidebar.curses.start_color"), \
                    patch("workmux.sidebar.curses.use_default_colors"), \
                    patch("workmux.sidebar.curses.COLORS", count, create=True), \
                    patch("workmux.sidebar.curses.init_pair") as init_pair, \
                    patch("workmux.sidebar.curses.color_pair", side_effect=lambda pair: pair * 256):
                colors = status_attributes()

                self.assertEqual(colors, {"working": 256, "attention": 512,
                                          "finished": 768, "alert": 1024,
                                          "git-clean": 1280, "git-dirty": 1536,
                                          "git-conflict": 1792})
                self.assertEqual([call.args[1] for call in init_pair.call_args_list],
                                 [curses.COLOR_RED, curses.COLOR_RED,
                                  curses.COLOR_GREEN, amber,
                                  curses.COLOR_BLUE, amber, curses.COLOR_RED])

    def test_only_the_filled_heart_dims_between_beats(self):
        row = SidebarRow("$1", "@1", "└ ✦ 1:build", "working", prefix="└ ")
        for attribute in (curses.A_BOLD, curses.A_REVERSE | curses.A_DIM):
            for resting in (False, True):
                with self.subTest(attribute=attribute, resting=resting):
                    screen = Mock()
                    screen.getmaxyx.return_value = (20, 80)
                    draw_row(screen, 2, row, attribute, {"working": 256}, working_resting=resting)
                    gutter = (attribute & curses.A_REVERSE) | 256 | (curses.A_DIM if resting else 0)
                    self.assertEqual([call.args for call in screen.addstr.call_args_list], [
                        (2, 0, "♥ └ ✦ 1:build", attribute),
                        (2, 2, "└", (attribute & curses.A_REVERSE) | curses.A_DIM),
                        (2, 0, "♥", gutter),
                    ])

    def test_agent_status_uses_gutter_without_changing_title_or_spark(self):
        for state, indicator in (('working', '♥'), ('attention', '▲'), ('finished', '▲')):
            for prefix in ('└', '│ └', '  └'):
                with self.subTest(state=state, prefix=prefix):
                    screen = Mock()
                    screen.getmaxyx.return_value = (20, 80)
                    # A title containing status symbols must be rendered verbatim.
                    text = f'{prefix} ✦ 2.1:♥ ▲ title'
                    row = SidebarRow('$1', '@1', text, state, pane='%7', prefix=prefix + ' ')
                    draw_row(screen, 2, row, curses.A_REVERSE | curses.A_DIM,
                             {state: 256}, working_resting=True)
                    self.assertEqual(screen.addstr.call_args_list[0].args,
                                     (2, 0, f'{indicator} {text}', curses.A_REVERSE | curses.A_DIM))
                    gutter = curses.A_REVERSE | 256 | (curses.A_DIM if state == 'working' else 0)
                    self.assertEqual(screen.addstr.call_args_list[-1].args, (2, 0, indicator, gutter))
                    self.assertEqual([call.args for call in screen.addstr.call_args_list[1:-1]], [
                        (2, 2 + index, guide, curses.A_REVERSE | curses.A_DIM)
                        for index, guide in enumerate(prefix) if guide in '│├└'
                    ])

    def test_native_alert_is_undimmed_in_the_gutter_with_or_without_color(self):
        for attr in (curses.A_BOLD, curses.A_REVERSE | curses.A_DIM):
            for colors in ({}, {"alert": 1024}):
                with self.subTest(attr=attr, colors=colors):
                    screen = Mock()
                    screen.getmaxyx.return_value = (20, 80)
                    row = SidebarRow("$1", "@1", "└ 1:logs ▲ in title", "alert", prefix="└ ")
                    draw_row(screen, 2, row, attr, colors)
                    self.assertEqual([call.args for call in screen.addstr.call_args_list], [
                        (2, 0, "▲ └ 1:logs ▲ in title", attr),
                        (2, 2, "└", (attr & curses.A_REVERSE) | curses.A_DIM),
                        (2, 0, "▲", (attr & ~curses.A_DIM) | colors.get("alert", 0)),
                    ])

    def test_idle_windows_are_hidden_and_children_are_in_window_order(self):
        sessions = [Session("$1", "one", "/tmp"), Session("$2", "two", "/tmp")]
        windows = [Window("$1", "@3", 3, "done", "finished"),
                Window("$1", "@2", 2, "question", "attention"),
                Window("$1", "@1", 1, "build", "working"),
                Window("$1", "@0", 0, "idle", "idle"),
                Window("$2", "@4", 1, "logs", "alert"),
                Window("$9", "@9", 0, "unmanaged", "working")]
        rows = sidebar_rows(sessions, windows)
        self.assertEqual([row.key for row in rows], [("$1", None), ("$1", "@1"), ("$1", "@2"),
                                                    ("$1", "@3"), ("$2", None), ("$2", "@4")])
        self.assertEqual([row.text for row in rows], ["1:one", "├ ✦ 1:build", "├ ✦ 2:question",
                                                     "└ ✦ 3:done", "2:two", "└ 1:logs"])

    def test_session_positions_change_without_changing_row_identity(self):
        alpha = Session("$8", "alpha", "/tmp")
        beta = Session("$2", "beta", "/tmp")
        original = sidebar_rows([beta], [])
        reordered = sidebar_rows([alpha, beta], [])
        self.assertEqual(original[0].text, "1:beta")
        self.assertEqual(reordered[0].text, "1:alpha")
        self.assertEqual(reordered[1].text, "2:beta")
        self.assertEqual(original[0].key, reordered[1].key)

    def test_row_identity_survives_renames_and_index_changes(self):
        session = Session("$1", "one", "/tmp")
        original = sidebar_rows([session], [Window("$1", "@3", 3, "old", "working")])
        changed = sidebar_rows([session], [Window("$1", "@3", 1, "new", "attention")])
        self.assertEqual(original[1].key, changed[1].key)
        self.assertNotEqual(original[1].text, changed[1].text)

    def test_labels_cannot_inject_terminal_controls(self):
        rows = sidebar_rows([Session("$1", "bad\x1b\tname", "/tmp")],
                            [Window("$1", "@1", 1, "window\x07\x1b\tname", "working")])
        self.assertEqual(rows[0].text, "1:bad  name")
        self.assertNotIn("\x1b", rows[1].text)
        self.assertNotIn("\x07", rows[1].text)
        self.assertNotIn("\t", rows[1].text)
