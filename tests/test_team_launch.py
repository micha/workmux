"""Check the launcher's plan and its behavior in a private tmux pane."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from workmux.core import TMUX_EXECUTABLE, Tmux, WorkmuxError
from workmux.team_launch import _plan, launch_bwrap
from workmux.team_worker import MOUNTS


@unittest.skipUnless(sys.platform == "linux", "Bubblewrap launcher is Linux-only")
class TeamLaunchTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wm-bwrap-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project ; # $"
        self.tools = self.root / "tools ; # $"
        self.project.mkdir()
        self.tools.mkdir()
        self.env = {"PATH": str(self.tools)}
        for executable in ("bwrap", "pi"):
            (self.tools / executable).touch(mode=0o700)

    def test_default_uses_host_filesystem_without_mount_or_environment_overrides(self):
        argv, mounts = _plan([], [], [], self.env)
        self.assertEqual(argv, [str(self.tools / "bwrap"), "--unshare-user", "--die-with-parent",
                                "--dev-bind", "/", "/", "--", str(self.tools / "pi")])
        self.assertEqual(mounts, {})

    def test_plan_canonicalizes_mounts_and_applies_parent_first(self):
        notes = self.project / "notes"
        notes.mkdir()
        protected = notes / "read only"
        protected.touch()
        alias = self.root / "alias"
        alias.symlink_to(notes)
        arguments = ["--mode-argument", 'quoted "word" ; $ literal\nnewline']
        argv, mounts = _plan([str(protected), str(self.project)], [str(alias), str(notes)], arguments, self.env)
        self.assertEqual(argv[6:], ["--ro-bind", str(self.project), str(self.project),
                                    "--dev-bind", str(notes), str(notes), "--ro-bind", str(protected), str(protected),
                                    "--", str(self.tools / "pi"), *arguments])
        self.assertEqual(mounts, {"read-only": [str(self.project), str(protected)], "read-write": [str(notes)]})

    def test_conflicting_or_invalid_mounts_do_not_launch(self):
        alias = self.root / "alias"
        alias.symlink_to(self.project)
        for read_only, read_write, message in [([str(alias)], [str(self.project)], "both read-only and writable"),
                                              (["/"], [], "directory other than"),
                                              ([], [str(self.root / "missing")], "Cannot use mount path")]:
            with self.subTest(read_only=read_only, read_write=read_write), \
                    patch.dict(os.environ, self.env, clear=True), patch("os.execv") as execv:
                with self.assertRaisesRegex(WorkmuxError, message):
                    launch_bwrap(read_only, read_write)
                execv.assert_not_called()

    def test_exec_failure_does_not_run_pi_without_bubblewrap(self):
        with patch.dict(os.environ, self.env, clear=True), patch("os.execv", side_effect=OSError("test")) as execv:
            with self.assertRaisesRegex(WorkmuxError, "Could not execute Bubblewrap"):
                launch_bwrap([], [])
        argv, _ = _plan([], [], [], self.env)
        execv.assert_called_once_with(argv[0], argv)


@unittest.skipUnless(sys.platform == "linux", "Bubblewrap launcher is Linux-only")
class BubblewrapIntegrationTest(unittest.TestCase):
    def test_mount_rules_are_opt_in_and_preserve_the_host_environment(self):
        executable = shutil.which("bwrap")
        if not executable or not shutil.which(TMUX_EXECUTABLE):
            self.skipTest("Bubblewrap and tmux are required")
        probe = subprocess.run([executable, "--unshare-user", "--dev-bind", "/", "/",
                                "--", sys.executable, "-c", "pass"], capture_output=True, text=True, timeout=5)
        if probe.returncode:
            self.skipTest(f"Bubblewrap namespaces are unavailable: {probe.stderr.strip()}")
        with tempfile.TemporaryDirectory(prefix="wm-bwrap-") as directory, ExitStack() as cleanup:
            root = Path(directory).resolve()
            project = root / "project #; $"
            notes = project / "notes #; $"
            outside = root / "outside"
            home = root / "home"
            runtime = root / "runtime"
            peloton = runtime / "pi-peloton"
            agent = home / ".pi" / "agent"
            sessions = home / "sessions"
            scratch = root / "tmp"
            cache = root / "cache"
            tools = root / "tools #; $"
            for path in (notes, outside, agent, sessions, peloton, scratch, cache, tools):
                path.mkdir(parents=True)
            protected_file = notes / "reference"
            protected_file.write_text("reference")
            peer_path = peloton / "host.sock"
            tmux = Tmux(socket=str(root / "tmux socket,#"), start_server=True, timeout=5)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
                peer.bind(str(peer_path))
                peer.listen()
                peer.settimeout(2)
                (tools / "pi").symlink_to(sys.executable)
                fake_pi = tools / "fake_pi.py"
                literal_args = ["--literal", 'words ; $(touch BAD) "quoted"\nnewline']
                fake_pi.write_text(f'''import errno, os, socket, subprocess, sys
from pathlib import Path

project, notes, protected_file, outside, host_peer, tmux, expected_args = {(
    tuple(map(str, (project, notes, protected_file, outside, peer_path))) + (TMUX_EXECUTABLE, literal_args))!r}
mode = sys.argv[1]
assert sys.argv[2:] == expected_args
assert os.getcwd() == project
assert os.isatty(0) and os.isatty(1) and os.tcgetpgrp(0) == os.getpgrp()
assert Path(protected_file).read_text() == "reference"
for path in (Path(project, mode), Path(protected_file)):
    if mode == "default":
        path.write_text("reference")
    else:
        try:
            path.write_text("unexpected")
        except OSError as error:
            assert error.errno == errno.EROFS, error
        else:
            raise AssertionError(f"writable: {{path}}")
for directory in (notes, outside, os.environ["HOME"], os.environ["PI_CODING_AGENT_DIR"],
                  os.environ["PI_CODING_AGENT_SESSION_DIR"], os.environ["TMPDIR"], os.environ["XDG_CACHE_HOME"]):
    Path(directory, mode + "-state").write_text(mode)
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
    peer.connect(host_peer)
    peer.sendall(mode.encode())
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
    peer.bind(str(Path(host_peer).with_name(f"{{mode}}-pi.sock")))
server = os.environ["TMUX"].rsplit(",", 2)[0]
pid = subprocess.check_output([tmux, "-S", server, "-N", "display-message", "-p", "-t",
                               os.environ["TMUX_PANE"], "#{{pane_pid}}"], text=True)
assert os.getsid(0) == int(pid)
assert Path("/proc", pid.strip(), "stat").is_file()
''')
                # Start a private server without inheriting another team's identity.
                env = {key: value for key, value in os.environ.items()
                       if key not in ("TMUX", "TMUX_PANE") and not key.startswith("WORKMUX_TEAM_")}
                env.update(HOME=str(home), XDG_RUNTIME_DIR=str(runtime), XDG_CACHE_HOME=str(cache),
                           PI_CODING_AGENT_DIR=str(agent), PI_CODING_AGENT_SESSION_DIR=str(sessions),
                           TMPDIR=str(scratch), PATH=str(tools) + os.pathsep + os.environ["PATH"])
                with patch.dict(os.environ, env, clear=True):
                    pane = tmux.run("new-session", "-dP", "-F", "#{pane_id}", "-s", "test", "-c", str(project),
                                    sys.executable, "-c", "import time; time.sleep(30)")
                cleanup.callback(tmux.run, "kill-server", missing_ok=True)
                tmux.run("set-option", "-p", "-t", pane, "remain-on-exit", "on")
                for mode, ro, rw in (("default", [], []), ("guarded", [".", str(protected_file)], [notes.name])):
                    with self.subTest(mode=mode):
                        # Import from the same environment in source and installed-package checks.
                        bootstrap = ("import sys; sys.path[:0] = " + repr(sys.path) + "; "
                                     "from workmux.team_launch import launch_bwrap; "
                                     f"launch_bwrap({ro!r}, {rw!r}, {[str(fake_pi), mode, *literal_args]!r})")
                        with patch.dict(os.environ, env, clear=True):
                            tmux.run("respawn-pane", "-k", "-t", pane, sys.executable, "-c", bootstrap)
                        status = ("display-message", "-p", "-t", pane)
                        deadline = time.monotonic() + 8
                        while time.monotonic() < deadline and tmux.run(*status, "#{pane_dead}") != "1":
                            time.sleep(.05)
                        output = tmux.run("capture-pane", "-pt", pane)
                        self.assertEqual(tmux.run(*status, "#{pane_dead_status}"), "0", output)
                        self.assertEqual((project / mode).exists(), mode == "default")
                        self.assertEqual(protected_file.read_text(), "reference")
                        for path in (notes, outside, home, agent, sessions, scratch, cache):
                            self.assertEqual((path / f"{mode}-state").read_text(), mode)
                        self.assertTrue((peloton / f"{mode}-pi.sock").is_socket())
                        mounts = tmux.run("show-options", "-pqv", "-t", pane, MOUNTS)
                        expected = {} if not ro else {"read-only": [str(project), str(protected_file)],
                                                      "read-write": [str(notes)]}
                        self.assertEqual(json.loads(mounts or "{}"), expected)
                        connection, _ = peer.accept()
                        with connection:
                            self.assertEqual(connection.recv(32).decode(), mode)


if __name__ == "__main__":
    unittest.main()
