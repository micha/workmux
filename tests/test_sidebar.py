"""Sidebar scrolling without a terminal, including full-loop refresh behavior."""

from contextlib import ExitStack
import curses
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from workmux.core import ActivitySnapshot, Pane, Window, Session, WorkmuxError
from workmux.git_status import GitStatus
from workmux.sidebar import (SidebarRow, _heart_pulse, _italic_attribute, draw_row, draw_text,
                             mouse_wheel_delta, run_sidebar, scroll_offset, sidebar_rows)

ITALIC = 1 << 31


class ScrollGeometryTests(unittest.TestCase):
    def test_scroll_clamps_in_both_directions(self):
        self.assertEqual(scroll_offset(0, 3, 20, 6), 3)
        self.assertEqual(scroll_offset(3, -3, 20, 6), 0)
        self.assertEqual(scroll_offset(0, -3, 20, 6), 0)
        self.assertEqual(scroll_offset(13, 3, 20, 6), 14)
        self.assertEqual(scroll_offset(14, 3, 20, 6), 14)

    def test_short_empty_resized_and_shrunken_lists(self):
        for total in (0, 1, 6):
            self.assertEqual(scroll_offset(4, 3, total, 6), 0)
        self.assertEqual(scroll_offset(14, 0, 20, 10), 10)
        self.assertEqual(scroll_offset(14, 0, 8, 6), 2)

    def test_wheel_direction_modifiers_and_other_mouse_events(self):
        with patch("workmux.sidebar.curses.BUTTON4_PRESSED", 64, create=True), \
                patch("workmux.sidebar.curses.BUTTON5_PRESSED", 128, create=True):
            self.assertEqual(mouse_wheel_delta(64), -3)
            self.assertEqual(mouse_wheel_delta(128), 3)
            self.assertEqual(mouse_wheel_delta(128 | curses.BUTTON_SHIFT), 3)
            self.assertEqual(mouse_wheel_delta(curses.BUTTON1_PRESSED), 0)

    def test_missing_button5_constant_is_supported(self):
        with patch("workmux.sidebar.curses.BUTTON5_PRESSED", 0, create=True):
            self.assertEqual(mouse_wheel_delta(0), 0)
            self.assertEqual(mouse_wheel_delta(curses.BUTTON4_PRESSED), -3)


class TreeRenderingTests(unittest.TestCase):
    def test_heart_beats_twice_each_second(self):
        for now, expected in ((0, (True, 0.7)), (0.699, (True, 0.7)),
                              (0.7, (False, 0.8)), (0.799, (False, 0.8)),
                              (0.8, (True, 0.9)), (0.899, (True, 0.9)),
                              (0.9, (False, 1)), (0.999, (False, 1)),
                              (1, (True, 1.7)), (1.7, (False, 1.8))):
            with self.subTest(now=now):
                self.assertEqual(_heart_pulse(now), expected)

    def test_explicit_prefix_guides_are_dim_only_and_preserve_selection(self):
        for prefix in ("├ ", "└ ", "│ ├ ", "│ └ ", "  ├ ", "  └ "):
            for attribute in (0, curses.A_BOLD, curses.A_REVERSE, curses.A_DIM,
                              curses.A_BOLD | curses.A_REVERSE,
                              curses.A_BOLD | curses.A_DIM | curses.A_REVERSE):
                for window, directory in ((None, None), ("@1", None), (None, "/jobs/repo")):
                    with self.subTest(prefix=prefix, attribute=attribute, directory=directory):
                        row = SidebarRow("$0", window, f"{prefix}label├│└", directory=directory,
                                         prefix=prefix)
                        screen = Mock()
                        screen.getmaxyx.return_value = (20, 80)
                        draw_row(screen, 2, row, attribute, {})
                        self.assertEqual([call.args for call in screen.addstr.call_args_list], [
                            (2, 0, f"  {row.text}", attribute),
                            *((2, 2 + index, guide, (attribute & curses.A_REVERSE) | curses.A_DIM)
                              for index, guide in enumerate(prefix) if guide in "│├└"),
                        ])

    def test_headers_are_dim_only_and_never_have_gutter_marker_or_git_suffix(self):
        for attribute in (0, curses.A_BOLD, curses.A_DIM | curses.A_REVERSE):
            with self.subTest(attribute=attribute):
                screen = Mock()
                screen.getmaxyx.return_value = (20, 80)
                row = SidebarRow("$0", None, "group", "working",
                                 git_status=GitStatus(("dirty", "ahead"), "main"), header=True)
                draw_row(screen, 2, row, attribute, {"working": 256, "git-dirty": 512},
                         session_marker="›", branch_italic=ITALIC)
                screen.addstr.assert_called_once_with(2, 0, "  group", curses.A_DIM)
                screen.getyx.assert_not_called()

    def test_spacers_draw_nothing(self):
        screen = Mock()
        screen.getmaxyx.return_value = (20, 80)
        row = SidebarRow("$0", None, "", "working",
                         git_status=GitStatus(("dirty", "ahead"), "main"), spacer=True)
        draw_row(screen, 2, row, curses.A_BOLD | curses.A_REVERSE, {"working": 256},
                 session_marker="›", branch_italic=ITALIC)
        screen.addstr.assert_not_called()
        screen.getyx.assert_not_called()

    def test_grouped_markers_and_status_keep_reserved_columns(self):
        for row, marker, indicator, color in (
            (SidebarRow("$0", None, "├ 1:repo", git_status=GitStatus(("dirty", "ahead")),
                        prefix="├ "), "›", "↑", "git-dirty"),
            (SidebarRow("$0", "@1", "│ └ ✦ 1:agent", "working", prefix="│ └ "),
             " ", "♥", "working"),
        ):
            with self.subTest(label=row.text):
                screen = Mock()
                screen.getmaxyx.return_value = (20, 80)
                attribute = curses.A_BOLD | curses.A_REVERSE
                draw_row(screen, 2, row, attribute, {color: 256}, session_marker=marker)
                calls = [call.args for call in screen.addstr.call_args_list]
                self.assertEqual(calls[0], (2, 0, f"{indicator}{marker}{row.text}", attribute))
                self.assertIn((2, 2, row.prefix[0], curses.A_REVERSE | curses.A_DIM), calls)
                gutter = curses.A_REVERSE | 256
                if row.state != "working":
                    gutter |= curses.A_BOLD
                self.assertEqual(calls[-1], (2, 0, indicator, gutter))

    def test_idle_team_rows_keep_agent_prefix_alignment_and_blank_gutter(self):
        for name, prefix in (("project", "└ "), ("group/project", "  └ ")):
            for state, indicator in (("idle", " "), ("working", "♥")):
                with self.subTest(name=name, state=state):
                    agent = Window("$0", "@1", 2, "team", state, "%7", title="Lead", pane_index=3)
                    parent = Window("$0", "@1", 2, "team", state, agents=(agent,))
                    row = sidebar_rows([Session("$0", name, "/jobs")], [parent])[-1]
                    self.assertEqual(row.text, f"{prefix}✦ 2.3:Lead")
                    self.assertEqual(row.key, ("$0", "%7"))
                    screen = Mock()
                    screen.getmaxyx.return_value = (20, 80)
                    attribute = curses.A_DIM | curses.A_REVERSE
                    draw_row(screen, 2, row, attribute, {"working": 256})
                    calls = [call.args for call in screen.addstr.call_args_list]
                    self.assertEqual(calls[0], (2, 0, f"{indicator} {row.text}", attribute))
                    self.assertIn((2, 2 + prefix.index("└"), "└", attribute), calls)
                    if state == "idle":
                        self.assertTrue(all(call[1] != 0 for call in calls[1:]))

    def test_idle_team_agents_and_native_alert_are_distinct_session_children(self):
        agents = tuple(Window("$0", "@1", 2, "team", "idle", f"%{index}",
                              title=role, pane_index=index)
                       for index, role in enumerate(("Lead", "Teammate 1", "Teammate 2")))
        parent = Window("$0", "@1", 2, "team", "alert", agents=agents)
        rows = sidebar_rows([Session("$0", "project", "/jobs")], [parent])
        self.assertEqual([row.key for row in rows],
                         [("$0", None), ("$0", "%0"), ("$0", "%1"), ("$0", "%2"), ("$0", "@1")])
        self.assertEqual([row.state for row in rows], [None, "idle", "idle", "idle", "alert"])
        self.assertEqual(rows[-1].text, "└ 2:team")
        self.assertIsNone(rows[-1].pane)
        self.assertTrue(all(row.text.startswith("├ ✦ ") for row in rows[1:-1]))

    def test_narrow_grouped_rows_do_not_restyle_ellipsis_as_a_guide(self):
        row = SidebarRow("$0", "@1", "│ └ label", prefix="│ └ ")
        for width, text, guide_columns in ((1, None, ()), (2, "…", ()), (3, " …", ()),
                                           (4, "  …", ()), (5, "  │…", (2,)),
                                           (6, "  │ …", (2,)), (7, "  │ └…", (2, 4))):
            with self.subTest(width=width):
                screen = Mock()
                screen.getmaxyx.return_value = (20, width)
                attribute = curses.A_BOLD | curses.A_REVERSE
                draw_row(screen, 2, row, attribute, {})
                calls = [call.args for call in screen.addstr.call_args_list]
                expected = [] if text is None else [(2, 0, text, attribute)]
                expected.extend((2, column, row.text[column - 2], curses.A_REVERSE | curses.A_DIM)
                                for column in guide_columns)
                self.assertEqual(calls, expected)

    def test_previous_marker_is_undimmed_in_the_spacer_beside_git_status(self):
        screen = Mock()
        screen.getmaxyx.return_value = (20, 80)
        row = SidebarRow("$1", None, "2:repo", git_status=GitStatus(("dirty", "ahead")))
        draw_row(screen, 2, row, curses.A_DIM | curses.A_REVERSE, {"git-dirty": 256},
                 session_marker="-")
        self.assertEqual([call.args for call in screen.addstr.call_args_list], [
            (2, 0, "↑-2:repo", curses.A_DIM | curses.A_REVERSE),
            (2, 1, "-", curses.A_REVERSE),
            (2, 0, "↑", curses.A_REVERSE | 256),
        ])

    def test_long_labels_end_with_ellipsis_on_every_row_type(self):
        git = GitStatus(("clean",), "feature")
        for row, expected in (
            (SidebarRow("$1", None, "1:session-long", git_status=git), "  1:session-lo…"),
            (SidebarRow("$1", None, "├ ⎇ checkout-long", directory="/job/checkout-long",
                        git_status=git, prefix="├ "), "  ├ ⎇ checkout…"),
            (SidebarRow("$1", "@2", "├ ✦ 2:agent-long", "working", prefix="├ "), "♥ ├ ✦ 2:agent-…"),
            (SidebarRow("$1", "@3", "└ 3:long-alert", "alert", prefix="└ "), "▲ └ 3:long-ale…"),
        ):
            with self.subTest(label=row.text):
                screen = Mock()
                screen.getmaxyx.return_value = (20, 16)
                draw_row(screen, 2, row, curses.A_REVERSE, {}, branch_italic=ITALIC)
                self.assertEqual(screen.addstr.call_args_list[0].args, (2, 0, expected, curses.A_REVERSE))
                screen.getyx.assert_not_called()  # A truncated name takes priority over the Git suffix.

    def test_text_ellipsis_counts_columns_and_keeps_combining_marks(self):
        for text, width, expected in (
            ("界e\u0301x", 5, "界e\u0301x"),
            ("e\u0301界abc", 5, "e\u0301界…"),
            ("ab界cd", 5, "ab…"),
            ("e\u0301a\u0301b\u0301c\u0301", 5, "e\u0301a\u0301b\u0301c\u0301"),
            ("Error:\nlong message", 12, "Error: lon…"),
        ):
            with self.subTest(text=text):
                screen = Mock()
                screen.getmaxyx.return_value = (20, width)
                draw_text(screen, 2, text)
                screen.addstr.assert_called_once_with(2, 0, expected, 0)

    def test_italics_require_both_curses_and_terminfo_support(self):
        with patch("workmux.sidebar.curses", Mock(spec=["termattrs"])):
            self.assertEqual(_italic_attribute(), 0)
        with patch("workmux.sidebar.curses.A_ITALIC", ITALIC, create=True), \
                patch("workmux.sidebar.curses.termattrs") as attrs:
            attrs.return_value = curses.A_DIM
            self.assertEqual(_italic_attribute(), 0)
            attrs.return_value |= ITALIC
            self.assertEqual(_italic_attribute(), ITALIC)

    def test_branch_suffix_is_subdued_and_fits_after_name_in_terminal_columns(self):
        for row, end, width, plain, styled in (
            (SidebarRow("$1", None, "2:界", git_status=GitStatus(("clean",), "main")),
             (2, 6), 14, " (main)", " main"),
            (SidebarRow("$1", "@2", "└ ⎇ api", directory="/job/api",
                        git_status=GitStatus(("dirty",), "feat/login"), prefix="└ "),
             (2, 9), 18, " (feat…)", " feat/l…"),
            (SidebarRow("$1", None, "└ 2:界", git_status=GitStatus(("clean",), "main"), prefix="└ "),
             (2, 8), 16, " (main)", " main"),
            (SidebarRow("$1", "@2", "│ └ ⎇ api", directory="/job/api",
                        git_status=GitStatus(("dirty",), "feat/login"), prefix="│ └ "),
             (2, 11), 20, " (feat…)", " feat/l…"),
            (SidebarRow("$1", None, "2:repo", git_status=GitStatus(("clean",), "界e\u0301-long")),
             (2, 8), 16, " (界e\u0301…)", " 界e\u0301-l…"),
            (SidebarRow("$1", None, "2:repo", git_status=GitStatus(("clean",), "feat\x1b")),
             (2, 8), 36, " (feat )", " feat "),
            (SidebarRow("$1", None, "2:repo", git_status=GitStatus(("clean",), "fix/npe")),
             (2, 8), 13, None, " fi…"),
        ):
            for italic, suffix in ((0, plain), (ITALIC, styled)):
                with self.subTest(label=row.text, width=width, italic=bool(italic)):
                    screen = Mock()
                    screen.getmaxyx.return_value = (20, width)
                    screen.getyx.return_value = end
                    attribute = curses.A_BOLD | curses.A_REVERSE
                    draw_row(screen, 2, row, attribute, {}, branch_italic=italic)
                    indicator = "~" if row.directory else " "
                    self.assertEqual(screen.addstr.call_args_list[0].args,
                                     (2, 0, f"{indicator} {row.text}", attribute))
                    suffix_calls = [call.args for call in screen.addstr.call_args_list[1:]
                                    if call.args[1] == end[1]]
                    self.assertEqual(suffix_calls, [] if suffix is None else [
                        (2, end[1], suffix, curses.A_DIM | curses.A_REVERSE | italic),
                    ])

    def test_literal_label_guides_are_not_treated_as_structural_prefixes(self):
        for window, directory in ((None, None), ("@1", None), (None, "/jobs/└ repo")):
            with self.subTest(window=window, directory=directory):
                screen = Mock()
                screen.getmaxyx.return_value = (20, 80)
                row = SidebarRow("$0", window, "└ literal├│", directory=directory)
                attribute = curses.A_BOLD | curses.A_REVERSE
                draw_row(screen, 2, row, attribute, {})
                screen.addstr.assert_called_once_with(2, 0, f"  {row.text}", attribute)


class _StopLoop(Exception):
    pass


class SidebarLoopTests(unittest.TestCase):
    def run_loop(self, actions, mouse_events=(), active=True, windows=(), checkouts=None, checkout_windows=None,
                 step=1.0, previous_sessions=None, markers=None, sessions=None, size=(10, 36)):
        """Advance a fake input clock; callable actions can resize or change tmux state."""
        tmux = Mock()
        tmux.repair_width.return_value = Pane("%0", "$0", "@0", True, active,
                                             36, 120, False, "/tmp")
        tmux.pane.side_effect = lambda _: tmux.repair_width.return_value
        tmux.sessions.return_value = (sessions if sessions is not None else
                                      [Session(f"${index}", f"repo-{index}", "/jobs") for index in range(20)])
        tmux.sidebar_snapshot.side_effect = lambda: SimpleNamespace(
            sessions=tmux.sessions.return_value, activity=ActivitySnapshot(list(windows), None, {}),
            checkout_windows=checkout_windows or {}, checkouts=checkouts or {}, git_statuses={},
            previous_sessions=dict(previous_sessions or {}),
        )
        screen = Mock()
        screen.getmaxyx.return_value = size  # Four rows are reserved for framing and messages.
        frames = []
        drawn = []
        screen.erase.side_effect = drawn.clear
        screen.refresh.side_effect = lambda: frames.append(list(drawn))
        actions = iter(actions)
        now = 0.0

        def getch():
            nonlocal now
            try:
                action = next(actions)
            except StopIteration:
                raise _StopLoop
            now += step
            return action(screen, tmux) if callable(action) else action

        screen.getch.side_effect = getch

        def draw(screen, y, row, attr, colors, *, session_marker, working_resting, branch_italic):
            drawn.append((row.key, attr))
            if markers is not None and session_marker != ' ':
                markers.append((len(frames), row.key, session_marker))

        with ExitStack() as stack:
            stack.enter_context(patch("workmux.sidebar.curses.wrapper", side_effect=lambda loop: loop(screen)))
            stack.enter_context(patch("workmux.sidebar.curses.curs_set"))
            mousemask = stack.enter_context(patch("workmux.sidebar.curses.mousemask"))
            stack.enter_context(patch("workmux.sidebar.curses.getmouse", side_effect=mouse_events))
            stack.enter_context(patch("workmux.sidebar.curses.BUTTON4_PRESSED", 64, create=True))
            stack.enter_context(patch("workmux.sidebar.curses.BUTTON5_PRESSED", 128, create=True))
            stack.enter_context(patch("workmux.sidebar.status_attributes", return_value={}))
            stack.enter_context(patch("workmux.sidebar._italic_attribute", return_value=0))
            stack.enter_context(patch("workmux.sidebar.time.monotonic", side_effect=lambda: now))
            stack.enter_context(patch("workmux.sidebar.draw_row", side_effect=draw))
            state = stack.enter_context(patch("workmux.sidebar.SidebarState")).return_value
            state.snapshot.side_effect = tmux.sidebar_snapshot
            with self.assertRaises(_StopLoop):
                run_sidebar(tmux, "%0")
            state.close.assert_called_once()
            self.assertTrue(mousemask.call_args.args[0] & 64)
            self.assertTrue(mousemask.call_args.args[0] & 128)
        return frames, tmux

    def test_no_keyboard_help_is_drawn(self):
        for active in (True, False):
            with self.subTest(active=active), patch("workmux.sidebar.draw_text") as draw:
                self.run_loop([-1], active=active)
                draw.assert_not_called()

    def test_selection_error_is_drawn_and_cleared_on_success(self):
        def fail_selection(screen, tmux):
            tmux.select_session.side_effect = [WorkmuxError("Selection failed"), None]
            return curses.KEY_ENTER

        with patch("workmux.sidebar.draw_text") as draw:
            frames, _ = self.run_loop([fail_selection, curses.KEY_ENTER])
        self.assertEqual(len(frames), 3)  # Initial view, error, then cleared message.
        self.assertEqual(draw.call_count, 1)
        self.assertEqual(draw.call_args.args[1:], (8, "Selection failed", curses.A_DIM))

    def test_other_sessions_and_children_are_dim_even_when_selected(self):
        windows = [Window('$0', '@0', 0, 'local', 'working'),
                Window('$1', '@1', 1, 'remote', 'attention')]
        frames, _ = self.run_loop([curses.KEY_DOWN], windows=windows,
                                  checkouts={'$1': ('/jobs/repo',)})
        for key, attribute in frames[-1]:
            self.assertEqual(bool(attribute & curses.A_DIM), key[0] != '$0')
            if key[0] != '$0':
                self.assertFalse(attribute & curses.A_BOLD)
        attributes = dict(frames[-1])
        self.assertTrue(attributes[('$0', None)] & curses.A_BOLD)
        selected = attributes[('$1', None)]
        self.assertTrue(selected & curses.A_REVERSE)
        self.assertTrue(selected & curses.A_DIM)

    def test_idle_team_text_stays_dim_not_bold_in_current_window_and_when_selected(self):
        local = tuple(Window("$0", "@0", 0, "team", state, f"%{index + 1}", pane_index=index)
                      for index, state in enumerate(("idle", "idle", "working")))
        remote = Window("$1", "@1", 1, "other team", "idle", "%4")
        windows = [Window("$0", "@0", 0, "team", "working", agents=local),
                   Window("$1", "@1", 1, "other team", "idle", agents=(remote,))]
        sessions = [Session("$0", "local", "/jobs"), Session("$1", "remote", "/jobs")]
        for active in (False, True):
            with self.subTest(active=active):
                frames, _ = self.run_loop([curses.KEY_DOWN], windows=windows, active=active,
                                          sessions=sessions, size=(12, 40))
                for frame in frames:
                    attributes = dict(frame)
                    for pane in ("%1", "%2", "%4"):
                        attribute = attributes[("$1" if pane == "%4" else "$0", pane)]
                        self.assertTrue(attribute & curses.A_DIM)
                        self.assertFalse(attribute & curses.A_BOLD)
                    self.assertTrue(attributes[("$0", "%3")] & curses.A_BOLD)
                if active:
                    self.assertEqual(dict(frames[-1])[("$0", "%2")], curses.A_DIM | curses.A_REVERSE)

    def test_idle_team_selection_targets_each_agent_but_native_alert_targets_window(self):
        agents = tuple(Window("$0", "@0", 0, "team", "idle", f"%{index + 1}")
                       for index in range(3))
        windows = [Window("$0", "@0", 0, "team", "alert", agents=agents)]
        _, tmux = self.run_loop([curses.KEY_ENTER, curses.KEY_DOWN, curses.KEY_ENTER,
                                curses.KEY_DOWN, curses.KEY_ENTER, curses.KEY_DOWN, curses.KEY_ENTER],
                               windows=windows, sessions=[Session("$0", "project", "/jobs")],
                               size=(12, 40))
        self.assertEqual([(call.args, call.kwargs) for call in tmux.select_window.call_args_list], [
            (("$0", "@0", "%0"), {"destination_pane": "%1"}),
            (("$0", "@0", "%0"), {"destination_pane": "%2"}),
            (("$0", "@0", "%0"), {"destination_pane": "%3"}),
            (("$0", "@0", "%0"), {}),
        ])

    def test_group_headers_are_dim_unmarked_and_skipped_by_all_navigation_keys(self):
        sessions = [Session('$0', 'a/one', '/jobs'), Session('$1', 'a/two', '/jobs'),
                    Session('$2', 'b/three', '/jobs'), Session('$3', 'flat', '/jobs')]
        markers = []
        frames, _ = self.run_loop([curses.KEY_DOWN, ord('j'), curses.KEY_DOWN, ord('j'),
                                   curses.KEY_UP, ord('k')], sessions=sessions, markers=markers,
                                  previous_sessions={'$0': '$2'}, size=(12, 36))
        self.assertEqual([next(key for key, attr in frame if attr & curses.A_REVERSE)
                          for frame in frames], [('$0', None), ('$1', None), ('$2', None),
                                                ('$3', None), ('$0', None), ('$3', None), ('$2', None)])
        for frame in frames:
            for key, attribute in frame:
                if key[0].startswith('group:'):
                    self.assertEqual(attribute, curses.A_DIM)
                elif key[0].startswith('spacer:'):
                    self.assertEqual(attribute, 0)
        self.assertTrue(all(key[0].startswith('$') for _, key, _ in markers))
        self.assertEqual([(key, marker) for frame, key, marker in markers if frame == 0],
                         [(('$0', None), '›'), (('$2', None), '-')])

    def test_header_and_spacer_clicks_are_noops_and_keep_keyboard_selection(self):
        sessions = [Session('$0', 'team/one', '/jobs'), Session('$1', 'team/two', '/jobs'),
                    Session('$2', 'other/three', '/jobs')]
        frames, tmux = self.run_loop(
            [curses.KEY_MOUSE, curses.KEY_MOUSE, curses.KEY_ENTER],
            [(0, 2, 1, 0, curses.BUTTON1_CLICKED), (0, 2, 4, 0, curses.BUTTON1_CLICKED)],
            sessions=sessions,
        )
        tmux.select_session.assert_called_once_with('$0', '%0')
        tmux.select_window.assert_not_called()
        self.assertTrue(all(dict(frame)[('$0', None)] & curses.A_REVERSE for frame in frames))

    def test_click_after_scrolling_past_headers_and_spacers_uses_stable_session_id(self):
        sessions = [Session(f'${index}', f'group-{index}/repo', '/jobs') for index in range(6)]
        _, tmux = self.run_loop(
            [curses.KEY_MOUSE, curses.KEY_MOUSE, curses.KEY_MOUSE],
            [(0, 2, 2, 0, 128), (0, 2, 3, 0, curses.BUTTON1_PRESSED),
             (0, 2, 5, 0, curses.BUTTON1_PRESSED)],
            sessions=sessions,
        )
        tmux.select_session.assert_called_once_with('$2', '%0')

    def test_navigation_keeps_first_group_session_header_visible_when_it_fits(self):
        sessions = [Session('$0', 'one', '/jobs'), Session('$1', 'two', '/jobs'),
                    Session('$2', 'team/first', '/jobs'), Session('$3', 'team/last', '/jobs')]
        frames, _ = self.run_loop(
            [curses.KEY_MOUSE, curses.KEY_DOWN, curses.KEY_DOWN, curses.KEY_DOWN, curses.KEY_UP],
            [(0, 2, 2, 0, 128)], sessions=sessions, size=(6, 36),
        )
        self.assertEqual([frame[0][0] for frame in frames], [
            ('$0', None), ('group:$2', None), ('$1', None), ('group:$2', None),
            ('$2', None), ('group:$2', None),
        ])
        self.assertEqual(frames[-1][1][0], ('$2', None))
        self.assertTrue(frames[-1][1][1] & curses.A_REVERSE)

    def test_single_row_viewport_prioritizes_session_over_its_header(self):
        sessions = [Session('$0', 'team/only', '/jobs')]
        frames, _ = self.run_loop([-1], sessions=sessions, size=(5, 36))
        self.assertEqual([key for key, _ in frames[-1]], [('$0', None)])

    def test_selected_group_removal_falls_back_to_selectable_current_session(self):
        sessions = [Session('$0', 'a/one', '/jobs'), Session('$1', 'b/two', '/jobs')]

        def remove(screen, tmux):
            tmux.sessions.return_value = tmux.sessions.return_value[:1]
            return -1

        frames, _ = self.run_loop([curses.KEY_DOWN, remove, curses.KEY_ENTER], sessions=sessions)
        self.assertTrue(dict(frames[-1])[('$0', None)] & curses.A_REVERSE)
        self.assertEqual([key for key, _ in frames[-1]], [('group:$0', None), ('$0', None)])

    def test_session_markers_follow_history_without_changing_label_attributes(self):
        previous_sessions = {'$0': '$1'}
        windows = [Window('$1', '@1', 1, 'agent', 'attention', '%9')]
        markers = []

        def change_history(screen, tmux):
            previous_sessions['$0'] = '$2'
            return -1

        frames, _ = self.run_loop([change_history], active=False, windows=windows, markers=markers,
                                  checkouts={'$1': ('/jobs/repo',)}, previous_sessions=previous_sessions)
        self.assertEqual(markers, [(0, ('$0', None), '›'), (0, ('$1', None), '-'),
                                   (1, ('$0', None), '›'), (1, ('$2', None), '-')])
        before, after = frames
        self.assertEqual(dict(before)[('$0', None)], curses.A_BOLD)
        self.assertEqual(dict(before)[('$1', None)], curses.A_DIM)
        self.assertEqual(before, after)

    def test_wheel_survives_refreshes_without_focus_or_activation(self):
        for active in (True, False):
            with self.subTest(active=active):
                frames, tmux = self.run_loop([curses.KEY_MOUSE, -1, -1],
                                             [(0, 2, 2, 0, 128)], active=active)
                self.assertEqual([frame[0][0] for frame in frames], [("$0", None), ("$3", None)])
                tmux.select_session.assert_not_called()
                tmux.select_window.assert_not_called()
                tmux.toggle_sidebar.assert_not_called()

    def test_keyboard_resumes_following_unchanged_selection(self):
        frames, _ = self.run_loop([curses.KEY_MOUSE, curses.KEY_DOWN, curses.KEY_UP],
                                  [(0, 2, 2, 0, 128)])
        self.assertEqual([frame[0][0] for frame in frames],
                         [("$0", None), ("$3", None), ("$1", None), ("$0", None)])
        self.assertTrue(frames[2][0][1] & curses.A_REVERSE)

    def test_click_after_scroll_targets_stable_session_id(self):
        _, tmux = self.run_loop([curses.KEY_MOUSE, curses.KEY_MOUSE],
                                [(0, 2, 2, 0, 128), (0, 2, 2, 0, curses.BUTTON1_PRESSED)])
        tmux.select_session.assert_called_once_with("$4", "%0")

    def test_click_after_scroll_targets_stable_child_id(self):
        windows = [Window("$0", f"@{index}", index, "build", "working") for index in range(6)]
        _, tmux = self.run_loop([curses.KEY_MOUSE, curses.KEY_MOUSE],
                                [(0, 2, 2, 0, 128), (0, 2, 2, 0, curses.BUTTON1_PRESSED)],
                                windows=windows)
        tmux.select_window.assert_called_once_with("$0", "@3", "%0")

    def test_keyboard_checkout_selection_uses_path_and_parent_session(self):
        _, tmux = self.run_loop([curses.KEY_DOWN, curses.KEY_ENTER],
                                checkouts={'$0': ('/jobs/repos/api',)})
        tmux.select_checkout.assert_called_once_with('$0', '/jobs/repos/api', '%0')
        tmux.select_session.assert_not_called()
        tmux.select_window.assert_not_called()

    def test_click_checkout_and_sibling_agent_target_distinct_stable_identities(self):
        path = '/jobs/repos/api'
        windows = [Window('$0', '@7', 1, 'agent', 'working', roots=(path,))]
        _, tmux = self.run_loop([curses.KEY_MOUSE, curses.KEY_MOUSE],
                                [(0, 2, 2, 0, curses.BUTTON1_PRESSED),
                                 (0, 2, 3, 0, curses.BUTTON1_PRESSED)],
                                windows=windows, checkouts={'$0': (path,)})
        tmux.select_checkout.assert_called_once_with('$0', path, '%0')
        tmux.select_window.assert_called_once_with('$0', '@7', '%0')

    def test_idle_checkout_window_focus_maps_back_to_checkout_row(self):
        def change_focus(screen, tmux):
            tmux.repair_width.return_value = Pane('%0', '$0', '@7', True, False,
                                                 36, 120, False, '/jobs')
            return -1
        frames, _ = self.run_loop([change_focus], active=False,
                                  checkouts={'$0': ('/jobs/repos/api',)},
                                  checkout_windows={('$0', '/jobs/repos/api'): '@7'})
        self.assertEqual(frames[-1][1][0], ('$0', 'checkout:/jobs/repos/api'))
        self.assertTrue(frames[-1][1][1] & curses.A_BOLD)

    def test_scrolling_both_directions_and_clamping(self):
        frames, _ = self.run_loop([curses.KEY_MOUSE] * 9,
                                  [(0, 2, 2, 0, button) for button in
                                   [128, 128, 128, 128, 128, 128, 64, 64, 64]])
        self.assertEqual([int(frame[0][0][0][1:]) for frame in frames],
                         [0, 3, 6, 9, 12, 14, 11, 8, 5])

    def test_key_repeat_does_not_fetch_focus_or_global_state_per_key(self):
        frames, tmux = self.run_loop([ord('j')] * 50, step=0.001)
        tmux.repair_width.assert_called_once_with('%0')
        tmux.sidebar_snapshot.assert_called_once_with()
        tmux.pane.assert_not_called()
        self.assertTrue(dict(frames[-1])[('$10', None)] & curses.A_REVERSE)

    def test_q_checks_current_focus_even_before_scheduled_refresh(self):
        def gained_focus(screen, tmux):
            tmux.pane.side_effect = None
            tmux.pane.return_value = Pane('%0', '$0', '@0', True, True, 36, 120, False, '/tmp')
            return ord('q')

        _, tmux = self.run_loop([gained_focus], active=False, step=0.001)
        tmux.toggle_sidebar.assert_called_once_with('%0')
        tmux.sidebar_snapshot.assert_called_once_with()

    def test_idle_redraws_only_when_a_working_row_is_visible(self):
        keys = [-1] * 32
        step = 0.0625
        frames, _ = self.run_loop(keys, step=step)
        self.assertEqual(len(frames), 1)
        visible = Window('$0', '@0', 0, 'running', 'working')
        frames, _ = self.run_loop(keys, windows=[visible], step=step)
        self.assertEqual(len(frames), 9)  # Initial draw plus four brightness changes per cycle.
        offscreen = Window('$19', '@19', 0, 'running', 'working')
        frames, _ = self.run_loop(keys, windows=[offscreen], step=step)
        self.assertEqual(len(frames), 1)

    def test_resize_and_row_removal_clamp_without_selection_snapback(self):
        def resize(screen, tmux):
            screen.getmaxyx.return_value = (22, 36)  # Eighteen visible rows.
            return curses.KEY_RESIZE

        def remove(screen, tmux):
            tmux.sessions.return_value = tmux.sessions.return_value[:4]
            return -1

        frames, _ = self.run_loop([curses.KEY_MOUSE, curses.KEY_MOUSE, resize, remove],
                                  [(0, 2, 2, 0, 128), (0, 2, 2, 0, 128)])
        self.assertEqual([frame[0][0] for frame in frames],
                         [("$0", None), ("$3", None), ("$6", None), ("$2", None), ("$0", None)])

    def test_mouse_errors_and_coordinates_outside_pane_are_ignored(self):
        frames, tmux = self.run_loop([curses.KEY_MOUSE] * 3,
                                     [curses.error(), (0, -1, 2, 0, 128), (0, 2, 10, 0, 128)])
        self.assertTrue(all(frame[0][0] == ("$0", None) for frame in frames))
        tmux.select_session.assert_not_called()
