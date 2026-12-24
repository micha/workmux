"""Check the shared activity examples independently of tmux or an Apple SDK."""

import json
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import unittest

from workmux.activity import encode_snapshot


FIXTURES = Path(__file__).parent / "fixtures" / "activity"
CASES = json.loads((FIXTURES / "cases.json").read_bytes())
LOCATION = {"session_id", "session_name", "window_id", "window_index", "window_name"}
AGENT = LOCATION | {"pane_id", "pane_index", "title", "phase", "settlement",
                    "health", "role", "team_context", "state"}


class ActivityFixtureTests(unittest.TestCase):
    def test_shared_public_frames_and_locations(self):
        files = {p.name for p in FIXTURES.glob("*.json")} - {"cases.json"}
        self.assertEqual(files, {c["frame"] for c in CASES if c["frame"]})
        for name in files:
            with self.subTest(name=name):
                raw = (FIXTURES / name).read_bytes()
                frame = json.loads(raw.decode("utf-8"))
                self.assertEqual(encode_snapshot(frame), raw)
                self.assertEqual(raw.count(b"\n"), 1)
                self.assertEqual(set(frame), {"version", "server_id", "agents", "alerts"})
                self.assertEqual(frame["version"], 2)
                self.assertTrue(frame["server_id"])
                for key, fields in (("agents", AGENT), ("alerts", LOCATION | {"visible"})):
                    locations = set()
                    for row in frame[key]:
                        self.assertEqual(set(row), fields)
                        loc = (row["session_id"], row["window_id"], row.get("pane_id"))
                        self.assertNotIn(loc, locations)
                        locations.add(loc)
                        for value in row.values():
                            if isinstance(value, str):
                                self.assertNotRegex(value, r"[\x00-\x1f\x7f-\x9f]")

    def test_index_and_projection_expectations_agree(self):
        self.assertEqual(len(CASES), len({c["name"] for c in CASES}))
        self.assertEqual({c["glyphs"] for c in CASES},
                         {"", "♥", "▲", "✓", "♥ ▲", "♥ ✓", "▲ ✓", "♥ ▲ ✓"})
        priority = [None, "idle", "finished", "working", "attention"]
        for case in CASES:
            with self.subTest(case=case["name"]):
                self.assertEqual(case["unknown"], int(case["frame"] is None))
                if case["frame"] is None:
                    continue
                frame = json.loads((FIXTURES / case["frame"]).read_bytes())
                states = {}
                for row in frame["agents"]:
                    pane = row["pane_id"]
                    states[pane] = max(states.get(pane), row["state"], key=priority.index)
                counts = {s: list(states.values()).count(s) for s in priority[2:]}
                self.assertEqual(case["counts"], counts)
                amber = any(a["visible"] for a in frame["alerts"])
                present = (counts["working"], counts["attention"] or amber, counts["finished"])
                self.assertEqual(case["glyphs"], " ".join(g for g, n in zip("♥▲✓", present) if n))

    def test_controlled_producer_emits_selected_frame_and_stops(self):
        with tempfile.TemporaryDirectory() as root:
            control = Path(root) / "control file"
            control.write_text("question")
            with subprocess.Popen([sys.executable, str(FIXTURES / "watch.py"), f"--socket={control}",
                                   "agent", "watch", "--json"], stdout=subprocess.PIPE) as child:
                try:
                    self.assertTrue(select.select([child.stdout], [], [], 5)[0])
                    self.assertEqual(child.stdout.readline(), (FIXTURES / "question.json").read_bytes())
                    control.write_text("exit")
                    self.assertEqual(child.wait(timeout=5), 1)
                finally:
                    if child.poll() is None:
                        child.kill()
