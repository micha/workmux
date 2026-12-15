import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from workmux.activity import FRAME_LIMIT, agent_snapshot, encode_snapshot
from workmux.core import Tmux, WorkmuxError


def session(sid="$1", name="backend", managed="1"):
    return f"S\t{sid}\t{name}\t\t{managed}\t"


def pane(pid="%1", *, sid="$1", wid="@4", index="2", flags="!", state="working",
         dead="0", sidebar="", report=None, title="title", border="", name="window",
         pane_index="0", team=None):
    fields = team or ["", "", "", "", "", ""]
    if report is None:
        report = json.dumps({"state": state}) if state is not None else ""
    return "P\t" + "\t".join([*fields, sid, wid, index, flags, pid, sidebar, dead,
                                 report, pane_index, title, border, name])


class ActivityProjectionTests(unittest.TestCase):
    def snapshot(self, *rows):
        with patch.object(Tmux, "read", return_value="\n".join(rows)) as read:
            result = agent_snapshot(Tmux(server="private", socket="/tmp/private socket"))
        read.assert_called_once()
        return result

    def test_one_read_only_queue_forces_no_start_and_explicit_managed_join(self):
        rows = "\n".join([session(), session("$2", "unmanaged", "0"), pane(), pane(sid="$2")])
        original = Tmux.read
        seen = []
        def read(reader, *args, **kwargs):
            seen.append((reader, args, kwargs))
            return rows
        with patch.object(Tmux, "read", read), patch.object(Tmux, "run") as run:
            result = agent_snapshot(Tmux(server="chosen", socket="/tmp/socket"))
        reader, args, kwargs = seen[0]
        self.assertEqual(len(seen), 1)
        self.assertFalse(reader.start_server)
        self.assertEqual((reader.server, reader.socket), ("chosen", "/tmp/socket"))
        self.assertEqual(args[:2], ("list-sessions", "-F"))
        self.assertEqual(args[3:7], (";", "list-panes", "-a", "-F"))
        self.assertEqual(len(args), 8)
        self.assertNotIn("#(", " ".join(args))
        self.assertEqual(kwargs, {})  # Bounded defaults; no missing_ok discovery path.
        run.assert_not_called()
        self.assertEqual(Tmux.read, original)
        self.assertEqual(result, {"version": 1, "has_native_alerts": False, "agents": [{
            "session_id": "$1", "session_name": "backend", "window_id": "@4",
            "window_index": 2, "window_name": "window", "pane_id": "%1",
            "pane_index": 0, "title": "title", "state": "working", "team_context": None}]})

    def test_sidebar_order_linked_locations_and_duplicate_locations(self):
        result = self.snapshot(session("$2", "zeta"), session("$1", "alpha"),
            pane("%1", state="finished"), pane("%2", state="working"),
            pane("%3", state="attention"), pane("%3", state="attention"),
            pane("%4", wid="@1", index="1"), pane("%3", sid="$2"))
        self.assertEqual([(row["session_id"], row["window_id"], row["pane_id"])
                          for row in result["agents"]],
                         [("$1", "@1", "%4"), ("$1", "@4", "%3"),
                          ("$1", "@4", "%2"), ("$1", "@4", "%1"), ("$2", "@4", "%3")])

    def test_visibility_reuses_report_alert_and_process_validation(self):
        rows = [session(), pane("%1", state="attention", flags="*"),
                pane("%2", state="finished", flags="*"),
                pane("%3", state="working", flags="*"),
                pane("%4", report='{"state":"working","pid":123}'),
                pane("%5", dead="1"), pane("%6", sidebar="1"),
                pane("%7", state=None), pane("%8", report="invalid")]
        with patch("workmux.core.os.kill", side_effect=ProcessLookupError):
            result = self.snapshot(*rows)
        self.assertEqual([row["pane_id"] for row in result["agents"]], ["%3"])
        self.assertEqual(self.snapshot(session(), pane(state=None)),
                         {"version": 1, "has_native_alerts": True, "agents": []})

    def test_native_alert_flag_matches_visible_managed_window_triangles(self):
        for flags in ("*", "!", "#", "~"):
            with self.subTest(flags=flags):
                snapshot = self.snapshot(session(), pane(state=None, flags=flags))
                self.assertIs(snapshot["has_native_alerts"], flags != "*")
                self.assertEqual(snapshot["agents"], [])

        snapshot = self.snapshot(session(), session("$2", managed="0"),
                                 pane(state=None, flags="*"), pane(sid="$2", state=None))
        self.assertIs(snapshot["has_native_alerts"], False)
        self.assertEqual(snapshot["agents"], [])

    def test_native_alert_flag_is_separate_from_classified_agent_activity(self):
        for state in ("working", "attention", "finished"):
            with self.subTest(state=state):
                classified = self.snapshot(session(), pane(state=state))
                self.assertIs(classified["has_native_alerts"], False)
                self.assertEqual([row["state"] for row in classified["agents"]], [state])
                mixed = self.snapshot(session(), pane(state=state),
                                      pane("%2", wid="@5", state=None))
                self.assertIs(mixed["has_native_alerts"], True)
                self.assertEqual(mixed["agents"], classified["agents"])

    def test_native_alert_flag_preserves_unrelated_triangle_beside_idle_team(self):
        launch = "a" * 32
        metadata = json.dumps({"panes": ["%1", "%2", "%3"], "team": {
            "id": "b" * 32, "directory": "/private/never-public", "retain_workers": False}})
        team = [metadata, "123", launch, launch + ":456", "1", ""]
        rows = [session(), *(pane(f"%{index}", state=None, team=team) for index in (1, 2, 3))]
        with patch("workmux.teams.process_details", return_value=(100, "S", 122, 123)):
            snapshot = self.snapshot(*rows)
        self.assertIs(snapshot["has_native_alerts"], True)
        self.assertEqual([row["state"] for row in snapshot["agents"]], ["idle"] * 3)

    def test_verified_team_role_order_idle_context_and_stale_registration(self):
        launch = "a" * 32
        metadata = json.dumps({"panes": ["%3", "%1", "%2"], "team": {
            "id": "b" * 32, "directory": "/private/never-public", "retain_workers": False}})
        def team(percent=53.5, registration=None):
            return [metadata, "123", launch, registration or launch + ":456", "1",
                    json.dumps({"launch": launch, "pid": 456, "percent": percent})]
        rows = [session(), pane("%2", state="finished", flags="*", team=team(65)),
                pane("%1", state=None, team=team(50)),
                pane("%3", state="working", team=team()),
                pane("%8", state=None, team=team()),
                pane("%9", state="working", team=team()),
                pane("%2", sid="$2", state=None, team=team(registration="c" * 32 + ":456")),
                session("$2", "second")]
        with patch("workmux.teams.process_details", return_value=(100, "S", 122, 123)) as identity:
            result = self.snapshot(*rows)
        self.assertEqual([row["pane_id"] for row in result["agents"]], ["%3", "%1", "%2", "%9"])
        self.assertEqual([row["state"] for row in result["agents"]], ["working", "idle", "idle", "working"])
        self.assertEqual([row["team_context"] for row in result["agents"]], [53.5, 50, 65, None])
        identity.assert_called_once_with(456)

    def test_sanitized_literal_labels_nullable_fields_and_private_data_exclusion(self):
        report = json.dumps({"state": "working", "roots": ["/secret/checkouts"]})
        result = self.snapshot(session(name="group/π\x1b\x07"),
            pane(report=report, title="π\x1b\x9f #[bold] literal", name="win\t\x01\x7f", pane_index=""))
        row = result["agents"][0]
        self.assertEqual(row["session_name"], "group/π  ")
        self.assertEqual(row["window_name"], "win   ")
        self.assertEqual(row["title"], "π   #[bold] literal")
        self.assertIsNone(row["pane_index"])
        self.assertNotIn("/secret", encode_snapshot(result).decode())
        empty_title = self.snapshot(session(), pane(title=" "))["agents"][0]
        self.assertIsNone(empty_title["title"])

    def test_failed_read_never_becomes_an_empty_snapshot(self):
        with patch.object(Tmux, "read", side_effect=WorkmuxError("query failed")):
            with self.assertRaisesRegex(WorkmuxError, "query failed"):
                agent_snapshot(Tmux())


class ActivityEncodingTests(unittest.TestCase):
    def test_empty_frame_is_exact_and_unicode_is_utf8_not_ascii_escape(self):
        self.assertEqual(encode_snapshot({"version": 1, "has_native_alerts": False, "agents": []}), b'{"version":1,"has_native_alerts":false,"agents":[]}\n')
        frame = encode_snapshot({"title": "π\nquote\""})
        self.assertIn("π".encode(), frame)
        self.assertEqual(frame.count(b"\n"), 1)
        self.assertEqual(json.loads(frame), {"title": "π\nquote\""})

    def test_size_boundary_counts_utf8_bytes_before_lf_and_does_not_truncate(self):
        overhead = len(encode_snapshot({"title": ""})) - 1
        text = "π" * ((FRAME_LIMIT - overhead) // 2)
        spare = FRAME_LIMIT - overhead - len(text.encode())
        frame = encode_snapshot({"title": text + "x" * spare})
        self.assertEqual(len(frame), FRAME_LIMIT + 1)
        with self.assertRaisesRegex(WorkmuxError, "4 MiB"):
            encode_snapshot({"title": text + "x" * (spare + 1)})

    def test_invalid_unicode_or_nonfinite_numbers_fail(self):
        for value in ("\udcff", float("nan"), float("inf")):
            with self.subTest(value=repr(value)), self.assertRaises(WorkmuxError):
                encode_snapshot({"title": value})


class BoundedTmuxReadTests(unittest.TestCase):
    def read_script(self, source, **kwargs):
        with tempfile.TemporaryDirectory(prefix="workmux-activity-read-") as directory:
            executable = Path(directory) / "fake tmux"
            executable.write_text(f"#!{sys.executable}\n" + source, encoding="utf-8")
            executable.chmod(0o700)
            with patch("workmux.core.TMUX_EXECUTABLE", str(executable)):
                return Tmux(socket=str(Path(directory) / "absent"), start_server=False).read(
                    "list-sessions", **kwargs)

    def test_exact_byte_bound_and_readonly_selector_flags(self):
        text = self.read_script("import sys\nassert sys.argv[1:5] == ['-S', sys.argv[2], '-N', '-f']\nsys.stdout.buffer.write(b'1234')\n", max_output=4)
        self.assertEqual(text, "1234")
        with self.assertRaisesRegex(WorkmuxError, "output limit"):
            self.read_script("import sys\nsys.stdout.buffer.write(b'12345')\n", max_output=4)

    def test_stderr_is_drained_but_bounded_and_never_logged(self):
        self.assertEqual(self.read_script("import sys\nsys.stderr.write('private diagnostics')\nprint('ok')\n"), "ok")
        with self.assertRaisesRegex(WorkmuxError, "output limit"):
            self.read_script("import sys\nsys.stderr.write('x' * 65537)\n")
        with self.assertRaises(WorkmuxError) as error:
            self.read_script("import sys\nsys.stdout.write('private payload')\nsys.stderr.write('secret')\nsys.exit(7)\n")
        self.assertEqual(str(error.exception), "Cannot read the selected tmux server (exit status 7).")

    def test_timeout_reaps_the_client_and_invalid_utf8_fails(self):
        started = time.monotonic()
        clients = []
        launch = subprocess.Popen
        def capture(*args, **kwargs):
            process = launch(*args, **kwargs)
            clients.append(process)
            return process
        with patch("workmux.core.subprocess.Popen", side_effect=capture):
            with self.assertRaisesRegex(WorkmuxError, "timed out"):
                self.read_script("import time\ntime.sleep(30)\n", timeout=0.1)
            self.assertLess(time.monotonic() - started, 3)
            self.assertEqual(len(clients), 1)
            self.assertIsNotNone(clients[0].returncode)
            self.assertTrue(clients[0].stdout.closed)
            self.assertTrue(clients[0].stderr.closed)
        with self.assertRaisesRegex(WorkmuxError, "invalid UTF-8"):
            self.read_script("import sys\nsys.stdout.buffer.write(b'\\xff')\n")

    def test_missing_executable_is_actionable(self):
        with patch("workmux.core.TMUX_EXECUTABLE", "/nonexistent/workmux-test-tmux"):
            with self.assertRaisesRegex(WorkmuxError, "not installed"):
                Tmux(start_server=False).read("list-sessions")
