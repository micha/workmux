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
from workmux.activity_publish import Process


def session(sid="$1", name="backend", managed="1"):
    return f"S\t{sid}\t{name}\t\t{managed}\t"


def pane(pid="%1", *, sid="$1", wid="@4", index="2", flags="!", phase="working",
         settlement=None, dead="0", sidebar="", report=None, title="title", border="", name="window",
         pane_index="0", team=None):
    fields = team or ["", "", "", "", "", ""]
    if report is None:
        report = json.dumps({"phase": phase, "settlement": settlement}) if phase is not None else ""
    return "P\t" + "\t".join([*fields, sid, wid, index, flags, pid, sidebar, dead,
                                 report, pane_index, title, border, name])


class ActivityProjectionTests(unittest.TestCase):
    def snapshot(self, *rows):
        rows = list(rows)
        count = sum(row.startswith("S\t") for row in rows)
        if count and not any(row.startswith("P\t") for row in rows):
            rows.append(pane(phase=None, flags="*"))
        with patch.object(Tmux, "read", return_value="\n".join([*rows, f"I\t100\t1000\t{count}"])) as read, \
                patch("workmux.activity.process_identity", return_value=Process(20, 100)):
            result = agent_snapshot(Tmux(server="private", socket="/tmp/private socket"))
        read.assert_called_once()
        return result

    def test_one_read_only_queue_no_start_managed_join_and_only_safe_public_fields(self):
        rows = "\n".join([session(), session("$2", "unmanaged", "0"), pane(), pane(sid="$2"),
                          "I\t100\t1000\t2"])
        seen = []
        def read(reader, *args, **kwargs):
            seen.append((reader, args, kwargs))
            return rows
        with patch.object(Tmux, "read", read), patch.object(Tmux, "run") as run, \
                patch("workmux.activity.process_identity", return_value=Process(20, 100)):
            result = agent_snapshot(Tmux(server="chosen", socket="/tmp/socket"))
        reader, args, kwargs = seen[0]
        self.assertEqual(len(seen), 1)
        self.assertFalse(reader.start_server)
        self.assertEqual((reader.server, reader.socket), ("chosen", "/tmp/socket"))
        self.assertEqual(args[:2], ("list-sessions", "-F"))
        self.assertEqual(args[3:7], (";", "if-shell", "-F", "#{server_sessions}"))
        self.assertTrue(args[7].startswith("list-panes -a -F "))
        self.assertEqual(args[8:11], (";", "display-message", "-p"))
        self.assertEqual(len(args), 12)
        self.assertNotIn("#(", " ".join(args))
        self.assertEqual(kwargs, {})
        run.assert_not_called()
        self.assertEqual(set(result), {"version", "server_id", "agents", "alerts"})
        self.assertEqual(result["version"], 2)
        self.assertRegex(result["server_id"], r"^[0-9a-f]{64}$")
        self.assertEqual(result["agents"], [{
            "session_id": "$1", "session_name": "backend", "window_id": "@4",
            "window_index": 2, "window_name": "window", "pane_id": "%1",
            "pane_index": 0, "title": "title", "phase": "working", "settlement": None,
            "health": "manual", "role": None, "state": "working", "team_context": None}])
        self.assertEqual(result["alerts"], [{
            "session_id": "$1", "session_name": "backend", "window_id": "@4",
            "window_index": 2, "window_name": "window", "visible": False}])

    def test_both_arrays_follow_session_name_window_index_and_keep_linked_locations(self):
        result = self.snapshot(session("$2", "alpha"), session("$10", "zeta"),
            pane("%1", sid="$2", phase="idle", settlement="completed"),
            pane("%2", sid="$2"), pane("%3", sid="$2", phase="waiting"),
            pane("%3", sid="$2", phase="waiting"),
            pane("%4", sid="$2", wid="@1", index="1"),
            pane("%3", sid="$10", phase="waiting"))
        self.assertEqual([(r["session_id"], r["window_id"], r["pane_id"]) for r in result["agents"]],
                         [("$2", "@1", "%4"), ("$2", "@4", "%3"), ("$2", "@4", "%2"),
                          ("$2", "@4", "%1"), ("$10", "@4", "%3")])
        self.assertEqual([(r["session_id"], r["window_id"]) for r in result["alerts"]],
                         [("$2", "@1"), ("$2", "@4"), ("$10", "@4")])

    def test_waiting_selected_is_live_hidden_settlements_remain_and_native_alert_is_separate(self):
        result = self.snapshot(session(), pane("%1", phase="waiting", flags="*"),
                               pane("%2", phase="idle", settlement="completed", flags="*"),
                               pane("%3", flags="*"), pane("%4", dead="1", flags="*"),
                               pane("%5", sidebar="1", flags="*"))
        self.assertEqual([(r["pane_id"], r["state"]) for r in result["agents"]],
                         [("%1", "attention"), ("%3", "working"), ("%2", None)])
        self.assertEqual(result["agents"][-1]["settlement"], "completed")
        self.assertEqual(result["alerts"], [])
        native = self.snapshot(session(), pane(phase=None))["alerts"]
        self.assertEqual(len(native), 1)
        self.assertTrue(native[0]["visible"])

    def test_verified_team_roles_context_and_no_report_health_are_independent(self):
        launch = "a" * 32
        metadata = json.dumps({"panes": ["%3", "%1", "%2"], "team": {
            "id": "b" * 32, "directory": "/private/never-public", "retain_workers": False}})
        def team(percent):
            return [metadata, "123", launch, launch + ":456", "1",
                    json.dumps({"launch": launch, "pid": 456, "percent": percent})]
        with patch("workmux.teams.process_details", return_value=(100, "S", 122, 123)) as identity:
            result = self.snapshot(session(), pane("%2", phase=None, team=team(65)),
                                   pane("%1", phase=None, team=team(50)),
                                   pane("%3", team=team(53.5)))
        self.assertEqual([r["pane_id"] for r in result["agents"]], ["%3", "%1", "%2"])
        self.assertEqual([r["role"] for r in result["agents"]], ["lead", "teammate1", "teammate2"])
        self.assertEqual([r["health"] for r in result["agents"]], ["manual", None, None])
        self.assertEqual([r["team_context"] for r in result["agents"]], [53.5, 50, 65])
        identity.assert_called_once_with(456)

    def test_controls_are_spaces_labels_literal_and_private_data_is_excluded(self):
        report = json.dumps({"phase": "working", "settlement": None, "roots": ["/secret/checkouts"]})
        result = self.snapshot(session(name="group/π\x1b\x07"),
            pane(report=report, title="π\x1b\x9f #[bold] literal", name="win\t\x01\x7f", pane_index=""))
        row = result["agents"][0]
        self.assertEqual(row["session_name"], "group/π  ")
        self.assertEqual(row["window_name"], "win   ")
        self.assertEqual(row["title"], "π   #[bold] literal")
        self.assertIsNone(row["pane_index"])
        self.assertNotIn("/secret", encode_snapshot(result).decode())

    def test_failed_or_incomplete_read_never_becomes_empty(self):
        with patch.object(Tmux, "read", side_effect=WorkmuxError("query failed")):
            with self.assertRaisesRegex(WorkmuxError, "query failed"):
                agent_snapshot(Tmux())
        for output in ("", session(), "I\t100\t1000\t1",
                       "\n".join([session(), pane(sid="$2"), "I\t100\t1000\t1"]),
                       "\n".join([session(), session("$2"), pane(), "I\t100\t1000\t2"]),
                       "I\t100\t1000\t0\nI\t100\t1000\t0", "I\tbad\t1000\t0",
                       "S\tbroken\nI\t100\t1000\t1", "P\tbroken\nI\t100\t1000\t0"):
            with self.subTest(output=output), patch.object(Tmux, "read", return_value=output):
                with self.assertRaises(WorkmuxError):
                    agent_snapshot(Tmux())

    def test_malformed_numeric_columns_and_duplicate_sessions_fail_without_traceback(self):
        for rows in ((session(), pane(pane_index="9" * 5000), "I\t100\t1000\t1"),
                     (session(), pane(index="9" * 5000), "I\t100\t1000\t1"),
                     (session(), pane(pane_index=str(1 << 63)), "I\t100\t1000\t1"),
                     (session(), session(), pane(), "I\t100\t1000\t2")):
            with self.subTest(rows=tuple(len(row) for row in rows)), \
                    patch.object(Tmux, "read", return_value="\n".join(rows)), \
                    self.assertRaises(WorkmuxError):
                agent_snapshot(Tmux())

    def test_native_identity_stable_across_samples_but_birth_and_start_time_replace_it(self):
        original = self.snapshot(session())["server_id"]
        self.assertEqual(self.snapshot(session())["server_id"], original)
        output = "\n".join((session(), pane(phase=None, flags="*"), "I\t100\t1000\t1"))
        with patch.object(Tmux, "read", return_value=output), \
                patch("workmux.activity.process_identity", return_value=Process(21, 100)):
            self.assertNotEqual(agent_snapshot(Tmux())["server_id"], original)
        for identities in ((None,), (Process(20, 100), Process(21, 100))):
            with patch.object(Tmux, "read", return_value=output), \
                    patch("workmux.activity.process_identity", side_effect=identities), \
                    self.assertRaises(WorkmuxError):
                agent_snapshot(Tmux())

    def test_other_unix_fallback_is_read_only_pid_start_time_pair(self):
        with patch("workmux.activity.sys.platform", "freebsd14"), \
                patch("workmux.activity.process_identity") as native:
            first = self.snapshot(session())["server_id"]
            output = "\n".join((session(), pane(phase=None, flags="*"), "I\t100\t1001\t1"))
            with patch.object(Tmux, "read", return_value=output):
                second = agent_snapshot(Tmux())["server_id"]
            native.assert_not_called()
        self.assertNotEqual(first, second)


class ActivityEncodingTests(unittest.TestCase):
    def test_empty_frame_is_exact_and_unicode_is_utf8_not_ascii_escape(self):
        self.assertEqual(encode_snapshot({"version": 2, "server_id": "server", "agents": [], "alerts": []}),
                         b'{"version":2,"server_id":"server","agents":[],"alerts":[]}\n')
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
