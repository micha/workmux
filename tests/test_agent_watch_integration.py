"""Real watch subprocess pipes; servers, homes and fake tmux clients are private."""

import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import workmux
from workmux.activity import encode_snapshot
from workmux.core import Tmux


class WatchProcessMixin:
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="workmux-agent-watch-")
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
        self.buffers = {}

    def launch(self, command):
        process = subprocess.Popen(command, cwd=self.path, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        self.addCleanup(self.reap, process)
        self.buffers[process] = bytearray()
        return process

    @staticmethod
    def reap(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        process.stdout.close()
        process.stderr.close()

    def frame(self, process, timeout=4):
        deadline = time.monotonic() + timeout
        buffer = self.buffers[process]
        while b"\n" not in buffer:
            remaining = deadline - time.monotonic()
            self.assertGreater(remaining, 0, "watch frame was not flushed before deadline")
            ready, _, _ = select.select([process.stdout], [], [], max(0, remaining))
            self.assertTrue(ready, "watch frame was not flushed before deadline")
            chunk = os.read(process.stdout.fileno(), 65536)
            self.assertTrue(chunk, "watch exited before a full frame")
            buffer.extend(chunk)
        raw, _, rest = buffer.partition(b"\n")
        buffer[:] = rest
        raw = bytes(raw) + b"\n"
        self.assertEqual(encode_snapshot(json.loads(raw)), raw)
        return raw

    def assert_quiet_exit(self, process, expected, timeout=4):
        process.wait(timeout=timeout)
        self.assertEqual(process.returncode, expected)
        self.assertEqual(process.stderr.read(), b"")
        self.assertIsNotNone(process.poll())  # Reaped, not just signalled.

    def python_cli(self, setup):
        # Use the package under test even when running from a temporary cwd.
        # In check-install.sh this is the wheel's site-packages, not the checkout.
        package_parent = str(Path(workmux.__file__).resolve().parent.parent)
        return [sys.executable, "-c", f"import sys; sys.path.insert(0, {package_parent!r}); " + setup +
                "; from workmux.cli import main; raise SystemExit(main(['agent', 'watch', '--json']))"]


class WatchProcessTests(WatchProcessMixin, unittest.TestCase):
    def test_real_pipe_backpressure_times_out_without_traceback_or_full_frame(self):
        process = self.launch(self.python_cli(
            "import workmux.activity_watch as watch; "
            "watch.agent_snapshot = lambda _: {'version': 2, 'server_id': 'test', 'alerts': [], "
            "'agents': [{'title': 'x' * (2 * 1024 * 1024)}]}"))
        started = time.monotonic()
        # Do not drain stdout until the watcher has exited.
        process.wait(timeout=6)
        self.assertLess(time.monotonic() - started, 6)
        self.assertEqual(process.returncode, 1)
        output, errors = process.stdout.read(), process.stderr.read()
        self.assertTrue(output)
        self.assertFalse(output.endswith(b"\n"))
        self.assertIn(b"timed out", errors)
        self.assertNotIn(b"Traceback", errors)
        self.assertLess(len(errors), 256)

    def test_signals_during_blocked_output_exit_without_flush_retry(self):
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signum=signum):
                process = self.launch(self.python_cli(
                    "import workmux.activity_watch as watch; "
                    "watch.agent_snapshot = lambda _: {'version': 2, 'server_id': 'test', 'alerts': [], "
                    "'agents': [{'title': 'x' * (2 * 1024 * 1024)}]}"))
                ready, _, _ = select.select([process.stdout], [], [], 4)
                self.assertTrue(ready)
                self.assertTrue(os.read(process.stdout.fileno(), 1))
                process.send_signal(signum)
                self.assert_quiet_exit(process, 128 + signum, timeout=2)

    def test_signals_during_tmux_read_reap_the_child(self):
        executable = self.path / "fake tmux"
        pidfile = self.path / "client.pid"
        executable.write_text(f"#!{sys.executable}\nimport os, pathlib, time\n"
                              f"pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid()))\n"
                              "time.sleep(60)\n", encoding="utf-8")
        executable.chmod(0o700)
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signum=signum):
                pidfile.unlink(missing_ok=True)
                process = self.launch(self.python_cli(
                    f"import workmux.core as core; core.TMUX_EXECUTABLE = {str(executable)!r}"))
                deadline = time.monotonic() + 4
                while not pidfile.exists() or not pidfile.read_text():
                    self.assertLess(time.monotonic(), deadline, "fake tmux client did not start")
                    time.sleep(0.01)
                child_pid = int(pidfile.read_text())
                process.send_signal(signum)
                self.assert_quiet_exit(process, 128 + signum, timeout=2)
                self.assertEqual(process.stdout.read(), b"")
                with self.assertRaises(ProcessLookupError):
                    os.kill(child_pid, 0)


@unittest.skipUnless(shutil.which("tmux") and shutil.which("workmux"), "tmux and workmux launcher required")
class AgentWatchIntegrationTests(WatchProcessMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.socket = str(self.path / "socket ' with spaces;$")
        self.tmux = Tmux(socket=self.socket)
        self.addCleanup(self.tmux.run, "kill-server", missing_ok=True)

    def session(self):
        session, pane = self.tmux.run("new-session", "-ds", "project", "-P", "-F",
                                      "#{session_id}\t#{pane_id}", "exec sleep 120").split("\t")
        self.tmux.run("set-option", "-t", session, "@workmux", "1")
        return pane

    def report(self, pane):
        self.tmux.run("set-option", "-p", "-t", pane, "@workmux-agent", '{"phase":"working","settlement":null}')

    def watch(self, socket=None):
        return self.launch(["workmux", "--socket", socket or self.socket, "agent", "watch", "--json"])

    def test_changes_are_flushed_last_removal_is_empty_and_server_failure_is_not_empty(self):
        pane = self.session()
        self.report(pane)
        before = self.tmux.run("show-options", "-p", "-t", pane)
        expected = subprocess.run(["workmux", "--socket", self.socket, "agent", "list", "--json"],
                                  cwd=self.path, capture_output=True, timeout=5, check=True).stdout
        process = self.watch()
        self.assertEqual(self.frame(process), expected)
        self.assertEqual(self.tmux.run("show-options", "-p", "-t", pane), before)
        self.assertFalse(select.select([process.stdout], [], [], 0.2)[0], "unchanged snapshot was repeated")
        self.tmux.run("select-pane", "-t", pane, "-T", "renamed café '$; x")
        changed = json.loads(self.frame(process))
        self.assertEqual(changed["agents"][0]["title"], "renamed café '$; x")
        self.tmux.run("set-option", "-pu", "-t", pane, "@workmux-agent")
        cleared = json.loads(self.frame(process))
        self.assertEqual(cleared["version"], 2)
        self.assertEqual(cleared["server_id"], changed["server_id"])
        self.assertEqual(cleared["agents"], [])
        self.assertEqual(cleared["alerts"], [])
        self.tmux.run("kill-server")
        process.wait(timeout=5)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(bytes(self.buffers[process]) + process.stdout.read(), b"")
        errors = process.stderr.read()
        self.assertTrue(errors.startswith(b"workmux: "))
        self.assertNotIn(b"Traceback", errors)

    def test_closed_reader_is_quiet_before_first_frame_and_while_unchanged(self):
        self.session()
        for after_first in (False, True):
            with self.subTest(after_first=after_first):
                process = self.watch()
                if after_first:
                    self.assertEqual(json.loads(self.frame(process))["agents"], [])
                process.stdout.close()
                self.assert_quiet_exit(process, 0, timeout=3)

    def test_sleeping_watcher_stops_quietly_on_signals(self):
        self.session()
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signum=signum):
                process = self.watch()
                self.frame(process)
                process.send_signal(signum)
                self.assert_quiet_exit(process, 128 + signum, timeout=2)
                self.assertEqual(process.stdout.read(), b"")

    def test_missing_server_never_starts_or_emits_a_snapshot(self):
        socket = self.path / "absent socket;$"
        process = self.watch(str(socket))
        process.wait(timeout=5)
        self.assertEqual(process.returncode, 1)
        self.assertEqual(process.stdout.read(), b"")
        errors = process.stderr.read()
        self.assertTrue(errors.startswith(b"workmux: "))
        self.assertNotIn(b"Traceback", errors)
        self.assertFalse(socket.exists())


if __name__ == "__main__":
    unittest.main()
