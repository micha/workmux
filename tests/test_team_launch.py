"""Check the built-in launcher's policies and (when available) real mount behavior."""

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
from workmux.team_launch import WRITABLE, _check_bwrap, _plan, launch_bwrap


@unittest.skipUnless(sys.platform == "linux", "Bubblewrap launcher is Linux-only")
class TeamLaunchTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="wm-bwrap-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project ; # $"
        self.tools = self.root / "tools ; # $"
        self.home = self.root / "home"
        self.runtime = self.root / "run"
        self.agent = self.home / ".pi" / "agent"
        for directory in (self.project, self.tools, self.home, self.runtime, self.agent):
            directory.mkdir(parents=True, exist_ok=True)
        self.env = {"HOME": str(self.home), "XDG_RUNTIME_DIR": str(self.runtime), "PATH": str(self.tools)}
        for executable in ("bwrap", "pi"):
            path = self.tools / executable
            path.touch(mode=0o700)
        with_cwd = patch("workmux.team_launch.os.getcwd", return_value=str(self.project))
        with_cwd.start()
        self.addCleanup(with_cwd.stop)

    def test_plan_canonicalizes_grants_and_orders_nested_mounts(self):
        protected = self.project / "protected"
        special = protected / "allowed"
        special.mkdir(parents=True)
        alias = self.root / "alias"
        alias.symlink_to(special)
        arguments = ["--mode-argument", 'quoted "word" ; $ literal\nnewline']
        plan = _plan([str(protected)], [str(self.project), str(alias), str(special)], arguments, self.env)
        self.assertEqual(plan.writable, [str(self.project), str(special)])
        self.assertLess(plan.argv.index(str(self.project)), plan.argv.index(str(protected)))
        self.assertLess(plan.argv.index(str(protected)), plan.argv.index(str(special)))
        self.assertEqual(plan.argv[plan.argv.index(str(protected)) - 1], "--ro-bind")
        self.assertEqual(plan.argv[plan.argv.index(str(special)) - 1], "--bind")
        self.assertEqual(plan.argv[-len(arguments) - 2:], ["--", str(self.tools / "pi"), *arguments])
        self.assertNotIn("--new-session", plan.argv)
        self.assertNotIn("--unshare-pid", plan.argv)
        self.assertNotIn("--unshare-net", plan.argv)
        self.assertEqual(plan.peloton, self.runtime / "pi-peloton")
        self.assertFalse(plan.peloton.exists())  # Planning does not modify the host.

    def test_conflicting_or_invalid_mount_grants_do_not_launch(self):
        alias = self.root / "alias"
        alias.symlink_to(self.project)
        system = next((path for path in ("/nix/store", "/usr") if Path(path).is_dir()), None)
        cases = [([str(alias)], [str(self.project)], "both read-only and writable"),
                 ([], [str(self.home)], "broad or system"),
                 (["/"], [], "broad or system"),
                 ([], [str(self.root / "missing")], "Cannot use writable path")]
        if system:
            cases.append(([], [system], "broad or system"))
        for read_only, read_write, message in cases:
            with self.subTest(read_only=read_only, read_write=read_write), \
                    patch.dict(os.environ, self.env, clear=True), patch("os.execv") as execv:
                with self.assertRaisesRegex(WorkmuxError, message):
                    launch_bwrap(read_only, read_write)
                execv.assert_not_called()
        self.assertFalse((self.runtime / "pi-peloton").exists())

    def test_version_check_fails_closed(self):
        version = subprocess.CompletedProcess([str(self.tools / "bwrap"), "--version"], 0, "bubblewrap 0.10.1\n")
        with patch.dict(os.environ, self.env, clear=True), patch("os.execv") as execv, \
                patch("workmux.team_launch.subprocess.run", return_value=version) as run:
            with self.assertRaisesRegex(WorkmuxError, "Bubblewrap 0.11 or newer"):
                launch_bwrap([], [])
            self.assertEqual(run.call_args.args[0], version.args)
            execv.assert_not_called()
        self.assertFalse((self.runtime / "pi-peloton").exists())

    def test_project_is_read_only_even_when_other_mounts_are_supplied(self):
        external = self.root / "outside"
        external.mkdir()
        plan = _plan([], [str(external)], [], self.env)
        self.assertEqual(plan.writable, [str(external)])
        self.assertEqual(plan.argv[plan.argv.index(str(self.project)) - 1], "--ro-bind")

    def test_runtime_fallback_keeps_shared_socket_path(self):
        env = {key: value for key, value in self.env.items() if key != "XDG_RUNTIME_DIR"}
        plan = _plan([], [], [], env)
        self.assertEqual(plan.peloton, self.home / ".pi" / "peloton-runtime")
        index = plan.argv.index(str(plan.peloton))
        self.assertEqual(plan.argv[index - 1:index + 2], ["--bind", str(plan.peloton), str(plan.peloton)])


@unittest.skipUnless(sys.platform == "linux", "Bubblewrap launcher is Linux-only")
class BubblewrapIntegrationTest(unittest.TestCase):
    def test_real_mounts_keep_tmux_peloton_and_interactive_session(self):
        executable = shutil.which("bwrap")
        if not executable or not shutil.which(TMUX_EXECUTABLE):
            self.skipTest("Bubblewrap and tmux are required")
        try:
            _check_bwrap(executable)
        except WorkmuxError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory(prefix="wm-bwrap-") as directory, ExitStack() as cleanup:
            root = Path(directory).resolve()
            project = root / "project #; $"
            allowed = root / "allowed #; $"
            outside = root / "outside"
            protected = project / "protected"
            runtime = root / "runtime"
            home = root / "home"
            agent = home / ".pi" / "agent"
            tools = root / "tools #; $"
            peloton = runtime / "pi-peloton"
            for path in (project, allowed, outside, protected, runtime, home, agent, tools):
                path.mkdir(parents=True, exist_ok=True)
            probe = subprocess.run([executable, "--unshare-user", "--ro-bind", "/", "/",
                                    "--overlay-src", str(agent), "--tmp-overlay", str(agent),
                                    "--", sys.executable, "-c", "pass"], capture_output=True, text=True, timeout=5)
            if probe.returncode:
                self.skipTest(f"Bubblewrap namespaces or overlays are unavailable: {probe.stderr.strip()}")
            peloton.mkdir(mode=0o700)
            (agent / "auth.json").write_text("original")
            (outside / "readme").write_text("read me")
            (outside / "secret").write_text("secret")
            (home / "secret").write_text("secret")
            (home / "resource").write_text("relative resource")
            (runtime / "secret").write_text("secret")
            (root / "scratch-leak").touch()
            # Use a real server for TTY/session + pane-local metadata validation.
            tmux = Tmux(socket=str(root / "tmux socket,#"), start_server=True, timeout=5)
            peer_path = peloton / "host.sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
                peer.bind(str(peer_path))
                peer.listen()
                peer.settimeout(2)
                (tools / "pi").symlink_to(sys.executable)
                fake_pi = tools / "fake_pi.py"
                pi_arguments = ["--literal", 'words ; $(touch BAD) "quoted"\nnewline']
                script = f'''import json, os, socket, subprocess, sys
from pathlib import Path

project, protected, allowed, outside, host_peloton, outside_tmp, executable, expected_args = {(
    tuple(map(str, (project, protected, allowed, outside / "readme", peer_path, root / "scratch-leak")))
    + (TMUX_EXECUTABLE, pi_arguments))!r}
assert os.isatty(0) and os.isatty(1) and os.tcgetpgrp(0) == os.getpgrp()
assert os.getcwd() == project
assert sys.argv[1:] == expected_args
assert Path(outside).read_text() == "read me"
for name in (Path(outside).with_name("secret"), Path.home() / "secret", Path(outside_tmp),
             Path(os.environ["XDG_RUNTIME_DIR"]) / "secret"):
    assert not name.exists(), name
for name in (Path(outside), Path(protected) / "cannot-write"):
    try:
        name.write_text("no")
    except OSError:
        pass
    else:
        raise AssertionError(f"writable: {{name}}")
Path(allowed, "written").touch()
auth = Path(os.environ["PI_CODING_AGENT_DIR"]) / "auth.json"
assert auth.read_text() == "original"
assert (auth.parent / "../../resource").read_text() == "relative resource"
auth.write_text("private copy")
Path(os.environ["XDG_CACHE_HOME"], "scratch").touch()
Path("/tmp/wm-private").touch()
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
    sock.connect(host_peloton)
    sock.sendall(b"from sandbox")
with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
    sock.bind(str(Path(host_peloton).with_name(f"{{os.getpid()}}.sock")))
server = os.environ["TMUX"].rsplit(",", 2)[0]
pid = subprocess.check_output([executable, "-S", server, "-N", "display-message", "-p", "-t",
                               os.environ["TMUX_PANE"], "#{{pane_pid}}"], text=True)
assert os.getsid(0) == int(pid)
assert Path("/proc", pid.strip(), "stat").is_file()
Path(project, "complete").write_text(json.dumps(os.getpid()))
'''
                fake_pi.write_text(script)
                # The standalone pane must not inherit the caller's tmux or managed-team identity.
                env = {key: value for key, value in os.environ.items()
                       if key not in ("TMUX", "TMUX_PANE") and not key.startswith("WORKMUX_TEAM_")}
                env.update(HOME=str(home), XDG_RUNTIME_DIR=str(runtime),
                           SHELL=shutil.which("sh") or os.environ.get("SHELL", "/bin/sh"),
                           PI_CODING_AGENT_DIR=str(agent), PATH=str(tools) + os.pathsep + os.environ["PATH"])
                with patch.dict(os.environ, env, clear=True):
                    pane = tmux.run("new-session", "-dP", "-F", "#{pane_id}", "-s", "test", "-c", str(project),
                                    sys.executable, "-c", "import time; time.sleep(30)")
                    cleanup.callback(tmux.run, "kill-server", missing_ok=True)
                    tmux.run("set-option", "-p", "-t", pane, "remain-on-exit", "on")
                    # Python imports workmux before bwrap, including from installed-package checks.
                    bootstrap = ("import sys; sys.path[:0] = " + repr(sys.path) + "; "
                                 "from workmux.team_launch import launch_bwrap; "
                                 f"launch_bwrap({list(map(str, (protected, outside / 'readme', home / 'resource')))!r}, "
                                 f"{[str(allowed), str(project)]!r}, {[str(fake_pi), *pi_arguments]!r})")
                    tmux.run("respawn-pane", "-k", "-t", pane, sys.executable, "-c", bootstrap)
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline and tmux.run("display-message", "-p", "-t", pane, "#{pane_dead}") != "1":
                    time.sleep(.05)
                output = tmux.run("capture-pane", "-pt", pane)
                self.assertTrue((project / "complete").exists(), output)
                self.assertEqual(tmux.run("display-message", "-p", "-t", pane, "#{pane_dead_status}"), "0", output)
                self.assertEqual(json.loads(tmux.run("show-options", "-pqv", "-t", pane, WRITABLE)),
                                 sorted([str(allowed), str(project)]))
                self.assertEqual((agent / "auth.json").read_text(), "original")
                self.assertTrue((allowed / "written").is_file())
                self.assertTrue((peloton / f"{(project / 'complete').read_text()}.sock").is_socket())
                connection, _ = peer.accept()
                with connection:
                    self.assertEqual(connection.recv(32), b"from sandbox")


if __name__ == "__main__":
    unittest.main()
