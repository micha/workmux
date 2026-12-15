"""Agent-list CLI against private detached tmux servers, without sidebars."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from workmux.core import Tmux


def eventually(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("private tmux fixture did not reach expected state")


@unittest.skipUnless(shutil.which("tmux"), "tmux is required for integration tests")
class AgentListIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="workmux-agent-list-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        environment = dict(os.environ, HOME=directory.name, XDG_CONFIG_HOME=str(self.path / ".config"),
                           XDG_RUNTIME_DIR=directory.name, TMUX_TMPDIR=directory.name,
                           ENV=os.devnull, BASH_ENV=os.devnull)
        environment.pop("TMUX", None)
        environment.pop("TMUX_PANE", None)
        change = patch.dict(os.environ, environment, clear=True)
        change.start()
        self.addCleanup(change.stop)
        self.socket = str(self.path / "socket ' with spaces;$")
        self.tmux = Tmux(socket=self.socket)
        self.addCleanup(self.tmux.run, "kill-server", missing_ok=True)

    def session(self, name="project", *, managed=True, command="exec sleep 120", tmux=None):
        tmux = tmux or self.tmux
        session, window, pane = tmux.run("new-session", "-ds", name, "-P", "-F",
                                         "#{session_id}\t#{window_id}\t#{pane_id}", command).split("\t")
        if managed:
            tmux.run("set-option", "-t", session, "@workmux", "1", ";",
                     "set-option", "-t", session, "@workmux-dir", str(self.path / "private missing checkout"))
        return session, window, pane

    def report(self, pane, state="working", **fields):
        self.tmux.run("set-option", "-p", "-t", pane, "@workmux-agent", json.dumps({"state": state, **fields}))

    def split(self, window, command="exec sleep 120"):
        return self.tmux.run("split-window", "-hd", "-t", window, "-P", "-F", "#{pane_id}", command)

    def cli(self, selector=None, *, environment=None):
        return subprocess.run(["workmux", *(selector if selector is not None else ["--socket", self.socket]),
                               "agent", "list", "--json"], cwd=self.path,
                              env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)

    def snapshot(self, selector=None, *, environment=None):
        result = self.cli(selector, environment=environment)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.stdout.count(b"\n"), 1)
        self.assertTrue(result.stdout.endswith(b"\n"))
        snapshot = json.loads(result.stdout.decode("utf-8"))
        self.assertEqual(set(snapshot), {"version", "has_native_alerts", "agents"})
        self.assertEqual(snapshot["version"], 1)
        self.assertIsInstance(snapshot["has_native_alerts"], bool)
        return snapshot

    def rows(self, selector=None, *, environment=None):
        return self.snapshot(selector, environment=environment)["agents"]

    def observable_state(self):
        commands = ["show-options", "-s", ";", "show-options", "-g", ";",
                    "list-windows", "-a", "-F", "#{session_id} #{window_id} #{window_flags} #{window_layout}", ";",
                    "list-panes", "-a", "-F", "#{pane_id} #{pane_pid} #{pane_active} #{window_zoomed_flag}"]
        for session in self.tmux.run("list-sessions", "-F", "#{session_id}").splitlines():
            commands.extend((";", "show-options", "-t", session))
        for window in self.tmux.run("list-windows", "-a", "-F", "#{window_id}").splitlines():
            commands.extend((";", "show-options", "-w", "-t", window))
        for pane in self.tmux.run("list-panes", "-a", "-F", "#{pane_id}").splitlines():
            commands.extend((";", "show-options", "-p", "-t", pane))
        return self.tmux.run(*commands)

    def test_multiple_agents_keep_linked_locations_and_awkward_labels_without_writes(self):
        beta, window, first = self.session("beta")
        alpha, _, _ = self.session("alpha café '$; x")
        unmanaged, _, hidden = self.session("unmanaged", managed=False)
        second = self.split(window)
        for pane in (first, second, hidden):
            self.report(pane, roots=["/private/root"], pid=os.getpid())
        self.tmux.run("select-pane", "-t", first, "-T", "review café <literal>", ";",
                      "select-pane", "-t", second, "-T", "second '$; π", ";",
                      "set-option", "-w", "-t", window, "pane-border-status", "top", ";",
                      "set-option", "-w", "-t", window, "pane-border-format",
                      "\t#[bold]#{pane_title}#[default]\r\n", ";",
                      "rename-window", "-t", window, "work café '$; x", ";",
                      "link-window", "-ds", beta + ":", "-t", alpha + ":7")
        before = self.observable_state()
        directories = sorted(path.relative_to(self.path) for path in self.path.rglob("*") if path.is_dir())
        rows = self.rows()
        self.assertEqual(self.observable_state(), before)
        self.assertEqual(sorted(path.relative_to(self.path) for path in self.path.rglob("*") if path.is_dir()), directories)
        self.assertEqual(self.tmux.run("list-clients"), "")
        self.assertEqual([(row["session_id"], row["window_id"], row["pane_id"]) for row in rows],
                         [(alpha, window, first), (alpha, window, second),
                          (beta, window, first), (beta, window, second)])
        self.assertEqual([row["window_index"] for row in rows], [7, 7, 0, 0])
        self.assertEqual([row["pane_index"] for row in rows], [0, 1, 0, 1])
        self.assertTrue(rows[0]["session_name"].startswith("alpha"))
        self.assertIn("café", rows[0]["session_name"])
        self.assertEqual(rows[0]["title"], "review café <literal>")
        self.assertEqual(rows[1]["title"], "second '$; π")
        for row in rows:
            self.assertEqual(set(row), {"session_id", "session_name", "window_id", "window_index", "window_name",
                                        "pane_id", "pane_index", "title", "state", "team_context"})
            self.assertNotEqual(row["session_id"], unmanaged)
            self.assertEqual(row["state"], "working")
            self.assertIsNone(row["team_context"])
            for value in row.values():
                if isinstance(value, str):
                    self.assertFalse(any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in value))

    def test_passive_reports_follow_native_alerts_without_clearing_them(self):
        session, current, _ = self.session()
        self.tmux.run("set-option", "-g", "monitor-bell", "on")
        window, attention = self.tmux.run("new-window", "-d", "-t", session, "-P", "-F",
                                          "#{window_id}\t#{pane_id}",
                                          "sleep .1; printf '\\a'; exec sleep 120").split("\t")
        finished, working = self.split(window), self.split(window)
        for pane, state in ((attention, "attention"), (finished, "finished"), (working, "working")):
            self.report(pane, state)
        native = self.tmux.run("new-window", "-d", "-t", session, "-P", "-F", "#{window_id}",
                               "sleep .1; printf '\\a'; exec sleep 120")
        eventually(lambda: all("!" in self.tmux.run("display-message", "-p", "-t", target, "#{window_flags}")
                               for target in (window, native)))
        before = self.observable_state()
        self.assertEqual([(row["pane_id"], row["state"]) for row in self.rows()],
                         [(attention, "attention"), (working, "working"), (finished, "finished")])
        self.assertEqual(self.observable_state(), before)
        self.tmux.run("select-window", "-t", window)
        self.assertEqual([(row["pane_id"], row["state"]) for row in self.rows()], [(working, "working")])
        self.tmux.run("select-window", "-t", current)
        self.assertEqual([row["pane_id"] for row in self.rows()], [working])

    def test_native_alert_only_snapshot_clears_without_agent_rows_or_read_side_effects(self):
        session, current, _ = self.session()
        self.tmux.run("set-option", "-g", "monitor-bell", "on")
        native = self.tmux.run("new-window", "-d", "-t", session, "-P", "-F", "#{window_id}",
                               "sleep .1; printf '\\a'; exec sleep 120")
        eventually(lambda: "!" in self.tmux.run("display-message", "-p", "-t", native, "#{window_flags}"))
        before = self.observable_state()
        self.assertEqual(self.snapshot(), {"version": 1, "has_native_alerts": True, "agents": []})
        self.assertEqual(self.observable_state(), before)
        self.tmux.run("select-window", "-t", native, ";", "select-window", "-t", current)
        self.assertEqual(self.snapshot(), {"version": 1, "has_native_alerts": False, "agents": []})

    def test_verified_idle_team_context_requires_live_matching_registration(self):
        launch = "a" * 32
        _, window, first = self.session(command="exec sleep 120 # " + launch)
        second, third = self.split(window, "exec sleep 120 # " + launch), self.split(window, "exec sleep 120 # " + launch)
        panes = [third, first, second]
        metadata = {"panes": panes, "team": {"id": "b" * 32, "directory": str(self.path), "retain_workers": False}}
        self.tmux.run("set-option", "-w", "-t", window, "@workmux-team", json.dumps(metadata))
        for pane, percent in zip(panes, (53.5, 50, 65)):
            pid = self.tmux.run("display-message", "-p", "-t", pane, "#{pane_pid}")
            self.tmux.run("set-option", "-p", "-t", pane, "@workmux_team_expected_launch", launch, ";",
                          "set-option", "-p", "-t", pane, "@workmux_team_registration", launch + ":" + pid, ";",
                          "set-option", "-p", "-t", pane, "@workmux_team_context",
                          json.dumps({"launch": launch, "pid": int(pid), "percent": percent}))
        rows = self.rows()
        self.assertEqual([row["pane_id"] for row in rows], panes)
        self.assertEqual([row["state"] for row in rows], ["idle"] * 3)
        self.assertEqual([row["team_context"] for row in rows], [53.5, 50, 65])
        self.report(third, "attention")  # No native alert: verified member stays idle.
        self.assertEqual(self.rows()[0]["state"], "idle")
        self.tmux.run("set-option", "-p", "-t", third, "@workmux_team_registration", "c" * 32 + ":1")
        self.assertEqual([row["pane_id"] for row in self.rows()], panes[1:])

    def test_stale_dead_and_sidebar_reports_are_not_agents(self):
        _, window, stale = self.session()
        process = subprocess.Popen([sys.executable, "-c", "pass"])
        process.wait(timeout=5)
        self.report(stale, pid=process.pid)
        sidebar = self.split(window)
        self.report(sidebar)
        self.tmux.run("set-option", "-p", "-t", sidebar, "@workmux-sidebar", "1", ";",
                      "set-option", "-w", "-t", window, "remain-on-exit", "on")
        dead = self.split(window, "exit 0")
        self.report(dead)
        eventually(lambda: self.tmux.run("display-message", "-p", "-t", dead, "#{pane_dead}") == "1")
        self.assertEqual(self.rows(), [])

    def test_reachable_empty_differs_from_missing_server_without_startup(self):
        self.session()
        _, _, pane = self.session("unmanaged", managed=False)
        self.report(pane)
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b'{"version":1,"has_native_alerts":false,"agents":[]}\n')
        missing = self.path / "missing socket;$"
        result = self.cli(["--socket", str(missing)])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr.startswith(b"workmux: "))
        self.assertNotIn(b"Traceback", result.stderr)
        self.assertFalse(missing.exists())

    def test_explicit_named_socket_and_inferred_server_selection(self):
        _, _, pane = self.session()
        self.report(pane)
        named = Tmux(server="private-list-test")
        self.addCleanup(named.run, "kill-server", missing_ok=True)
        self.session("other", tmux=named)
        environment = dict(os.environ, TMUX=self.socket + ",123,0")  # Deliberately no TMUX_PANE.
        self.assertEqual([row["pane_id"] for row in self.rows([], environment=environment)], [pane])
        self.assertEqual(self.rows(["--server", named.server], environment=environment), [])
        environment["TMUX"] = str(self.path / "not the selected socket") + ",123,0"
        self.assertEqual([row["pane_id"] for row in self.rows(environment=environment)], [pane])


if __name__ == "__main__":
    unittest.main()
