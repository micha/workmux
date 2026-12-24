"""Shared snapshot, publisher election, and bounded window-status writes."""

import unittest
from unittest.mock import Mock, patch

from workmux.core import ActivitySnapshot, AgentActivity, Window, Tmux, WorkmuxError
from workmux.status import INDICATOR_OPTION, WindowIndicators


def row(pane, *, session="$0", window="@0", sidebar="", dead="0", managed="1",
        indicator="", flags="*", report="", name="work", title="", pane_index=""):
    return (f"{managed}\t{indicator}\t\t\t\t\t\t\t{session}\t{window}\t1\t{flags}\t{pane}\t"
            f"{sidebar}\t{dead}\t{report}\t{pane_index}\t{title}\t\t{name}")


class ActivitySnapshotTests(unittest.TestCase):
    def test_one_snapshot_reuses_aggregation_and_elects_oldest_live_owned_sidebar(self):
        output = "\n".join([
            row("%10", sidebar="1", indicator="old"),
            row("%2", sidebar="1", window="@1"),
            row("%1", sidebar="1", dead="1", window="@2"),
            row("%0", sidebar="1", managed="", window="@3"),
            row("%3", report='{"phase":"working","settlement":null}', indicator="old", name="name\twith tab"),
            row("%4", flags="!", report='{"phase":"waiting","settlement":null}', indicator="old"),
            "malformed",
        ])
        with patch.object(Tmux, "run", return_value=output) as run:
            snapshot = Tmux().activity_snapshot()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[:3], ("list-panes", "-a", "-F"))
        self.assertEqual(snapshot.publisher, "%2")
        self.assertEqual(snapshot.indicators, {("$0", "@0"): "old", ("$0", "@1"): "",
                                                ("$0", "@2"): ""})
        self.assertEqual([(w.id, w.state, w.pane) for w in snapshot.windows],
                         [("@0", "attention", "%4")])
        self.assertEqual([(a.pane, a.state) for a in snapshot.windows[0].agents],
                         [("%4", "attention"), ("%3", "working")])

    def test_empty_server_and_unmanaged_sidebars_have_no_publisher(self):
        for output in ("", row("%0", sidebar="1", managed="0")):
            with patch.object(Tmux, "run", return_value=output):
                snapshot = Tmux().activity_snapshot()
            self.assertIsNone(snapshot.publisher)
            self.assertEqual(snapshot.indicators, {})

    def test_window_name_tabs_survive_extended_snapshot(self):
        with patch.object(Tmux, "run", return_value=row("%0", report='{"phase":"working","settlement":null}',
                                                        name="name\twith tab")):
            snapshot = Tmux().activity_snapshot()
        self.assertEqual(snapshot.windows[0].name, "name\twith tab")


class WindowIndicatorTests(unittest.TestCase):
    def snapshot(self, states, *, publisher="%1", values=None):
        windows = [Window(session, window, index, "name", state)
                for index, ((session, window), state) in enumerate(states.items())]
        return ActivitySnapshot(windows, publisher, values if values is not None else
                                {key: "" for key in states})

    def test_only_one_publisher_writes_across_many_sidebars(self):
        snapshot = self.snapshot({("$0", "@0"): "working"})
        tmux = Mock()
        for pane in ("%0", "%1", "%2", "%10"):
            indicators = WindowIndicators(pane)
            indicators.update(snapshot)
            indicators.publish(tmux)
        tmux.run.assert_called_once()

    def test_working_windows_share_one_batch_and_keep_a_steady_heart(self):
        keys = (("$0", "@0"), ("$1", "@2"))
        finished = ("$1", "@3")
        states = {**dict.fromkeys(keys, "working"), finished: "finished"}
        indicators = WindowIndicators("%1")
        indicators.update(self.snapshot(states))
        tmux = Mock()
        indicators.publish(tmux)
        expected = {**dict.fromkeys(keys, "♥"), finished: "✓"}
        self.assertEqual(indicators.values, expected)
        batch = tmux.run.call_args.kwargs["input"]
        self.assertEqual(batch.count("set-option -w -t"), 3)
        self.assertIn(f"#{{!=:#{{{INDICATOR_OPTION}}},♥}}", batch)
        self.assertNotIn("refresh-client", batch)
        self.assertNotIn("status-interval", batch)
        self.assertNotIn("#[", batch)
        indicators.publish(tmux)
        indicators.update(self.snapshot(states, values=expected))
        indicators.publish(tmux)
        tmux.run.assert_called_once()

    def test_linked_windows_write_one_winner_without_oscillating_on_refresh(self):
        left, right, unmanaged = ("$0", "@7"), ("$1", "@7"), ("$2", "@7")
        for first, second, expected in (("idle", "finished", "✓"), ("alert", "working", "♥"),
                                        ("finished", "attention", "⚠")):
            for keys in ((left, right), (right, left)):
                with self.subTest(first=first, second=second, keys=keys):
                    states = {left: first, right: second, unmanaged: "attention"}
                    indicators = WindowIndicators("%1")
                    indicators.update(self.snapshot(states, values=dict.fromkeys(keys, "")))
                    tmux = Mock()
                    indicators.publish(tmux)
                    batch = tmux.run.call_args.kwargs["input"]
                    self.assertEqual(batch.count("set-option -w -t"), 1)
                    self.assertIn(expected, batch)
                    indicators.update(self.snapshot(states, values=dict.fromkeys(keys, expected)))
                    indicators.publish(tmux)
                    tmux.run.assert_called_once()

    def test_static_symbols_and_idle_clearing_write_only_on_change(self):
        values = {("$0", "@0"): "", ("$0", "@1"): "", ("$0", "@2"): "", ("$0", "@3"): "stale"}
        states = {("$0", "@0"): "attention", ("$0", "@1"): "finished", ("$0", "@2"): "alert"}
        indicators = WindowIndicators("%1")
        indicators.update(self.snapshot(states, values=values))
        tmux = Mock()
        indicators.publish(tmux)
        expected = dict(zip(values, ("⚠", "✓", "◆", "")))
        self.assertEqual(indicators.values, expected)
        indicators.update(self.snapshot(states, values=expected))
        indicators.publish(tmux)
        tmux.run.assert_called_once_with("source-file", "-", input=tmux.run.call_args.kwargs["input"])

    def test_idle_team_rows_do_not_publish_activity_or_mask_parent_alerts(self):
        key = ("$0", "@0")
        agents = tuple(AgentActivity(*key, 1, "team", f"%{index}", state="idle", team_context=percent)
                       for index, percent in enumerate((49.9, 50, 65)))
        for state, previous, expected in (("idle", "", ""), ("idle", "♥", ""),
                                          ("alert", "", "◆")):
            with self.subTest(state=state, previous=previous):
                snapshot = ActivitySnapshot([Window(*key, 1, "team", state, agents=agents)],
                                            "%9", {key: previous})
                indicators = WindowIndicators("%9")
                indicators.update(snapshot)
                tmux = Mock()
                indicators.publish(tmux)
                self.assertEqual(indicators.values, {key: expected})
                self.assertEqual(tmux.run.call_count, int(previous != expected))
                if previous != expected:
                    self.assertNotIn("status-format", tmux.run.call_args.kwargs["input"])
                indicators.update(ActivitySnapshot(snapshot.windows, "%9", {key: expected}))
                indicators.publish(tmux)
                self.assertEqual(tmux.run.call_count, int(previous != expected))

    def test_handoff_reads_existing_values_and_clears_stale_indicators(self):
        indicators = WindowIndicators("%2")
        tmux = Mock()
        key = ("$0", "@0")
        states = {key: "working"}
        indicators.update(self.snapshot(states))
        indicators.publish(tmux)
        indicators.update(self.snapshot(states, publisher="%2", values={key: "♥"}))
        indicators.publish(tmux)
        tmux.run.assert_not_called()
        indicators.update(self.snapshot({}, publisher="%2", values={key: "♥"}))
        indicators.publish(tmux)
        self.assertEqual(indicators.values, {key: ""})
        tmux.run.assert_called_once()
        indicators.update(self.snapshot(states))
        indicators.publish(tmux)
        tmux.run.assert_called_once()

    def test_races_are_best_effort_and_retry_without_claiming_success(self):
        indicators = WindowIndicators("%1")
        indicators.update(self.snapshot({("$0", "@0"): "working"}))
        tmux = Mock()
        tmux.run.side_effect = WorkmuxError("can't find window: @0")
        indicators.publish(tmux)
        self.assertEqual(indicators.values[("$0", "@0")], "")
        tmux.run.side_effect = None
        indicators.publish(tmux)
        self.assertEqual(indicators.values[("$0", "@0")], "♥")
        batch = tmux.run.call_args.kwargs["input"]
        self.assertIn("@workmux-sidebar", batch)
        self.assertIn("@workmux", batch)
        self.assertIn("pane_dead", batch)


if __name__ == "__main__":
    unittest.main()
