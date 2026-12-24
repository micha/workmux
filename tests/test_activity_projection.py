"""Single host projection from frozen cross-language input facts."""

from dataclasses import replace
import json
from pathlib import Path
import unittest

from workmux.activity_model import (AgentActivity, PaneReport, WindowAlert,
                                   project_activity, read_activity)
from workmux.core import ActivitySnapshot, Session
from workmux.sidebar import sidebar_rows
from workmux.sidebar_state import SidebarSnapshot, _decode, _encode


FIXTURES = Path(__file__).parent / "fixtures" / "activity"


class SharedProjectionTests(unittest.TestCase):
    def test_every_frozen_case_is_projected_from_facts_not_expected_states(self):
        cases = json.loads((FIXTURES / "cases.json").read_text())
        for case in cases:
            if case["frame"] is None:
                continue
            with self.subTest(case=case["name"]):
                frame = json.loads((FIXTURES / case["frame"]).read_text())
                agents = [AgentActivity(row["session_id"], row["window_id"], row["window_index"],
                          row["window_name"], row["pane_id"],
                          PaneReport(row["phase"], row["settlement"], row["health"])
                          if row["health"] is not None else None, row["role"],
                          title=row["title"], pane_index=row["pane_index"],
                          team_context=row["team_context"]) for row in frame["agents"]]
                alerts = [WindowAlert(row["session_id"], row["window_id"], row["window_index"],
                          row["window_name"]) for row in frame["alerts"]]
                projection = project_activity(agents, alerts)
                self.assertEqual([(a.session, a.id, a.pane, a.state) for a in projection.agents],
                                 [(a["session_id"], a["window_id"], a["pane_id"], a["state"])
                                  for a in frame["agents"]])
                self.assertEqual([a.visible for a in projection.alerts],
                                 [a["visible"] for a in frame["alerts"]])
                names = {row["session_id"]: row["session_name"]
                         for row in [*frame["agents"], *frame["alerts"]]}
                sessions = sorted((Session(key, name, "/unused") for key, name in names.items()),
                                  key=lambda session: session.name)
                rows = sidebar_rows(sessions, projection.windows)
                expected_rows = []
                for window in projection.windows:
                    expected_rows.extend((a.session, a.id, a.pane, a.state) for a in window.agents)
                    if window.state == "alert":
                        expected_rows.append((window.session, window.id, None, "alert"))
                self.assertEqual([(row.session, row.window, row.pane, row.state) for row in rows
                                  if row.window is not None], expected_rows)

    def test_waiting_survives_native_clear_and_settlement_remains_hidden_fact(self):
        waiting = AgentActivity("$0", "@0", 0, "work", "%1", PaneReport("waiting"))
        completed = replace(waiting, pane="%2", report=PaneReport("idle", "completed"))
        facts = [waiting, completed]
        before = project_activity(facts, [WindowAlert("$0", "@0", 0, "work")])
        after = project_activity(facts, [])
        self.assertEqual([a.state for a in before.agents], ["attention", "finished"])
        self.assertEqual([a.state for a in after.agents], ["attention", None])
        self.assertEqual(after.windows[0].state, "attention")
        self.assertEqual(after.agents[1].report.settlement, "completed")

    def test_cache_round_trip_preserves_hidden_reports_masked_alerts_and_team_identity(self):
        agents = [AgentActivity("$0", "@0", 0, "work", "%1", PaneReport("working", roots=("/private",))),
                  AgentActivity("$0", "@0", 0, "work", "%2", PaneReport("idle", "error")),
                  AgentActivity("$0", "@1", 1, "team", "%3", PaneReport("waiting", health="stale"),
                                role="lead", team_context=65)]
        projected = project_activity(agents, [WindowAlert("$0", "@0", 0, "work")])
        activity = ActivitySnapshot(projected.windows, "%9", {("$0", "@0"): "♥"},
                                    projected.agents, projected.alerts)
        snapshot = SidebarSnapshot([Session("$0", "group", "/private")], activity)
        self.assertEqual(_decode(_encode(snapshot)), snapshot)

    def test_parser_keeps_hidden_settlement_ignores_old_shape_and_dead_content(self):
        def row(pane, report, dead="0"):
            return "\t" * 6 + f'$0\t@0\t1\t*\t{pane}\t\t{dead}\t{report}\t0\ttitle\t\twork'
        projection = read_activity("\n".join([
            row("%1", '{"phase":"idle","settlement":"completed"}'),
            row("%2", '{"phase":"working","settlement":null}', "1"),
            row("%3", '{"state":"working"}'),
            row("%4", '{"phase":"idle","settlement":null}')]))
        self.assertEqual([(agent.pane, agent.state) for agent in projection.agents], [("%1", None)])
        self.assertEqual(projection.windows, [])
