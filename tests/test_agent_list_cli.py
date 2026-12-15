"""Machine-only CLI and shared producer/consumer fixture contracts."""

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from workmux.activity import encode_snapshot
from workmux.cli import main
from workmux.core import WorkmuxError


class AgentListCliTests(unittest.TestCase):
    def test_json_is_required_and_no_source_pane_is_accepted(self):
        for arguments in (("agent", "list"), ("agent", "list", "--json", "--pane", "%1")):
            with self.subTest(arguments=arguments), patch("workmux.cli.Tmux") as tmux, \
                    patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as error:
                    main(list(arguments))
                self.assertEqual(error.exception.code, 2)
                tmux.assert_not_called()

    def test_server_selectors_follow_existing_rules_without_source_pane(self):
        cases = (({}, [], "workmux", None),
                 ({"TMUX": "/tmp/current socket,123,0"}, [], "workmux", "/tmp/current socket"),
                 ({"TMUX": "/tmp/current,123,0"}, ["--server", "chosen"], "chosen", None),
                 ({"TMUX": "/tmp/current,123,0"}, ["--socket", "/tmp/other '$;"],
                  "workmux", "/tmp/other '$;"))
        for environment, selector, server, socket in cases:
            output = io.BytesIO()
            with self.subTest(selector=selector, environment=environment), \
                    patch.dict(os.environ, environment, clear=True), patch("workmux.cli.Tmux") as tmux, \
                    patch("workmux.activity.agent_snapshot", return_value={"version": 1, "has_native_alerts": False, "agents": []}) as sample, \
                    patch("sys.stdout", SimpleNamespace(buffer=output)):
                self.assertEqual(main([*selector, "agent", "list", "--json"]), 0)
            tmux.assert_called_once_with(server=server, socket=socket, start_server=False)
            sample.assert_called_once_with(tmux.return_value)
            tmux.return_value.report_agent_state.assert_not_called()
            self.assertEqual(output.getvalue(), b'{"version":1,"has_native_alerts":false,"agents":[]}\n')

    def test_snapshot_and_encoding_errors_emit_no_output(self):
        for failure in ("sample", "encoding"):
            output, errors = io.BytesIO(), io.StringIO()
            with self.subTest(failure=failure), patch.dict(os.environ, {}, clear=True), \
                    patch("workmux.cli.Tmux"), \
                    patch("workmux.activity.agent_snapshot", return_value={"version": 1, "has_native_alerts": False, "agents": []}) as sample, \
                    patch("workmux.activity.encode_snapshot", wraps=encode_snapshot) as encode, \
                    patch("sys.stdout", SimpleNamespace(buffer=output)), patch("sys.stderr", errors):
                operation = sample if failure == "sample" else encode
                operation.side_effect = WorkmuxError("bounded query failed")
                self.assertEqual(main(["agent", "list", "--json"]), 1)
            self.assertEqual(output.getvalue(), b"")
            self.assertEqual(errors.getvalue(), "workmux: bounded query failed\n")


class ActivityFixtureTests(unittest.TestCase):
    fixtures = Path(__file__).parent / "fixtures" / "activity"
    fields = {"session_id", "session_name", "window_id", "window_index", "window_name", "pane_id",
              "pane_index", "title", "state", "team_context"}

    def test_shared_examples_are_exact_compact_utf8_frames_with_public_fields_only(self):
        files = sorted(self.fixtures.glob("*.json"))
        self.assertEqual([path.name for path in files],
                         ["empty.json", "multiple-linked.json", "native-alert-only.json", "renamed-nullable.json"])
        for path in files:
            with self.subTest(fixture=path.name):
                raw = path.read_bytes()
                self.assertTrue(raw.endswith(b"\n"))
                self.assertEqual(raw.count(b"\n"), 1)
                data = json.loads(raw.decode("utf-8"))
                self.assertEqual(set(data), {"version", "has_native_alerts", "agents"})
                self.assertEqual(data["version"], 1)
                self.assertIsInstance(data["has_native_alerts"], bool)
                self.assertEqual(encode_snapshot(data), raw)
                locations = set()
                for row in data["agents"]:
                    self.assertEqual(set(row), self.fields)
                    self.assertIn(row["state"], ("attention", "working", "finished", "idle"))
                    location = (row["session_id"], row["window_id"], row["pane_id"])
                    self.assertNotIn(location, locations)
                    locations.add(location)
                    for value in row.values():
                        if isinstance(value, str):
                            self.assertFalse(any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value))

    def test_shared_examples_preserve_linked_identity_renames_and_nullable_labels(self):
        multiple = json.loads((self.fixtures / "multiple-linked.json").read_bytes())
        renamed = json.loads((self.fixtures / "renamed-nullable.json").read_bytes())["agents"][0]
        first = multiple["agents"][0]
        self.assertEqual({row["state"] for row in multiple["agents"]},
                         {"attention", "working", "finished", "idle"})
        self.assertEqual([row["session_id"] for row in multiple["agents"] if row["pane_id"] == "%7"],
                         ["$1", "$3"])
        for key in ("session_id", "window_id", "pane_id"):
            self.assertEqual(renamed[key], first[key])
        for key in ("session_name", "window_index", "window_name"):
            self.assertNotEqual(renamed[key], first[key])
        for key in ("pane_index", "title", "team_context"):
            self.assertIsNone(renamed[key])
        empty = json.loads((self.fixtures / "empty.json").read_bytes())
        native = json.loads((self.fixtures / "native-alert-only.json").read_bytes())
        self.assertEqual(empty["agents"], [])
        self.assertEqual(native["agents"], [])
        self.assertIs(empty["has_native_alerts"], False)
        self.assertIs(native["has_native_alerts"], True)


if __name__ == "__main__":
    unittest.main()
