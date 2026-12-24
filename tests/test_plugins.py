import hashlib
from importlib.resources import files
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from workmux.cli import main
from workmux.core import WorkmuxError
from workmux.plugins import PI_FILENAME, install_pi, pi_agent_dir, pi_extension, pi_status, uninstall_pi


def managed(body):
    return f"// workmux-managed: pi-notify sha256={hashlib.sha256(body).hexdigest()}\n".encode() + body


class PiPluginTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="workmux-pi-test-")
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / "agent ' $; with spaces"
        self.target = self.directory / "extensions" / PI_FILENAME

    def test_directory_precedence_and_home_default(self):
        with patch.dict(os.environ, {}, clear=True), patch("workmux.plugins.Path.home", return_value=self.directory):
            self.assertEqual(pi_agent_dir(), self.directory / ".pi" / "agent")
        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(self.directory)}):
            self.assertEqual(pi_agent_dir(), self.directory)
            self.assertEqual(pi_agent_dir("/explicit"), Path("/explicit"))
        with patch.dict(os.environ, {"HOME": str(self.directory)}):
            self.assertEqual(pi_agent_dir("~/pi"), self.directory / "pi")

    def test_install_is_idempotent_and_uninstall_is_scoped(self):
        self.target.parent.mkdir(parents=True)
        other = self.target.parent / "desktop-notify.ts"
        other.write_text("personal extension")
        settings = self.directory / "settings.json"
        settings.write_text('{"someSetting": true}')
        self.assertIn("Installed:", install_pi(str(self.directory)))
        self.assertEqual(self.target.read_bytes(), pi_extension())
        stat = self.target.stat()
        self.assertIn("Already installed:", install_pi(str(self.directory)))
        self.assertEqual(self.target.stat().st_mtime_ns, stat.st_mtime_ns)
        self.assertIn("Removed:", uninstall_pi(str(self.directory)))
        self.assertFalse(self.target.exists())
        self.assertEqual(other.read_text(), "personal extension")
        self.assertEqual(settings.read_text(), '{"someSetting": true}')
        self.assertIn("Not installed:", uninstall_pi(str(self.directory)))

    def test_missing_uninstall_creates_no_directories(self):
        self.assertIn("Not installed:", uninstall_pi(str(self.directory)))
        self.assertFalse(self.directory.exists())

    def test_install_updates_and_uninstall_removes_intact_older_versions(self):
        self.target.parent.mkdir(parents=True)
        older = managed(b"// older workmux extension\n")
        self.target.write_bytes(older)
        install_pi(str(self.directory))
        self.assertEqual(self.target.read_bytes(), pi_extension())
        self.target.write_bytes(older)
        uninstall_pi(str(self.directory))
        self.assertFalse(self.target.exists())
        self.assertEqual(list(self.target.parent.iterdir()), [])

    def test_both_operations_preserve_unowned_and_edited_files(self):
        self.target.parent.mkdir(parents=True)
        for content in (b"personal file", pi_extension() + b"// custom edit\n",
                        b"// workmux-managed: pi-notify sha256=bad\n", b""):
            for operation in (install_pi, uninstall_pi):
                with self.subTest(content=content[:60], operation=operation.__name__):
                    self.target.write_bytes(content)
                    with self.assertRaisesRegex(WorkmuxError, "unowned or edited"):
                        operation(str(self.directory))
                    self.assertEqual(self.target.read_bytes(), content)

    def test_symlinks_including_dangling_ones_are_not_followed(self):
        self.target.parent.mkdir(parents=True)
        other = self.directory / "outside.ts"
        for dangling in (False, True):
            if not dangling:
                other.write_bytes(pi_extension())
            else:
                other.unlink()
            self.target.symlink_to(other)
            for operation in (install_pi, uninstall_pi):
                with self.assertRaisesRegex(WorkmuxError, "symlink"):
                    operation(str(self.directory))
                self.assertTrue(self.target.is_symlink())
            if not dangling:
                self.assertEqual(other.read_bytes(), pi_extension())
            self.target.unlink()

    def test_cli_uses_explicit_directory_and_never_constructs_tmux(self):
        with patch("workmux.cli.Tmux") as tmux, patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(main(["pi", "install", "--agent-dir", str(self.directory)]), 0)
            self.assertTrue(self.target.exists())
            self.assertIn("/reload", stdout.getvalue())
            self.assertEqual(main(["pi", "uninstall", "--agent-dir", str(self.directory)]), 0)
            tmux.assert_not_called()

    def test_cli_honors_pi_environment_override(self):
        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(self.directory)}), \
                patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["pi", "install"]), 0)
            self.assertTrue(self.target.exists())
            self.assertEqual(main(["pi", "uninstall"]), 0)
            self.assertFalse(self.target.exists())

    def test_cli_reports_conflicts_and_filesystem_errors(self):
        self.target.parent.mkdir(parents=True)
        self.target.write_text("personal file")
        for operation in ("install", "uninstall"):
            with patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertEqual(main(["pi", operation, "--agent-dir", str(self.directory)]), 1)
                self.assertIn("Refusing", stderr.getvalue())
        with patch("workmux.plugins.pi_extension", side_effect=PermissionError("denied")), \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.target.unlink()
            self.assertEqual(main(["pi", "install", "--agent-dir", str(self.directory)]), 1)
            self.assertIn("denied", stderr.getvalue())

    def test_cli_rejects_old_commands_and_harness_selectors(self):
        arguments = (["pi"], ["install"], ["uninstall"], ["install", "pi"], ["uninstall", "pi"],
                     ["pi", "install", "pi"], ["pi", "uninstall", "pi"], ["agent", "hook"])
        arguments += tuple(["pi", action, harness] for action in ("install", "uninstall", "status")
                           for harness in ("opencode", "codex", "claude"))
        for command in arguments:
            with self.subTest(command=command), patch("workmux.cli.Tmux") as tmux, \
                    patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit) as error:
                main(command)
            self.assertEqual(error.exception.code, 2)
            tmux.assert_not_called()

    def test_status_reports_missing_current_older_and_conflicting_files(self):
        self.assertEqual(pi_status(str(self.directory)), ("not installed", self.target))
        self.assertFalse(self.directory.exists())
        install_pi(str(self.directory))
        timestamp = self.target.stat().st_mtime_ns
        self.assertEqual(pi_status(str(self.directory)), ("installed", self.target))
        self.assertEqual(self.target.stat().st_mtime_ns, timestamp)
        for content, expected in ((managed(b"// older version\n"), "installed (update available)"),
                                  (b"personal file", "conflict (unowned or edited file)"),
                                  (pi_extension() + b"// custom edit\n", "conflict (unowned or edited file)")):
            with self.subTest(expected=expected):
                self.target.write_bytes(content)
                self.assertEqual(pi_status(str(self.directory)), (expected, self.target))
                self.assertEqual(self.target.read_bytes(), content)
        self.target.unlink()
        self.target.symlink_to(self.directory / "missing")
        self.assertEqual(pi_status(str(self.directory)), ("conflict (symlink)", self.target))
        self.target.unlink()
        self.target.mkdir()
        self.assertEqual(pi_status(str(self.directory)), ("conflict (directory)", self.target))

    def test_cli_status_is_read_only_and_never_constructs_tmux(self):
        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(self.directory)}), \
                patch("workmux.cli.Tmux") as tmux, patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(main(["pi", "status"]), 0)
            self.assertEqual(stdout.getvalue(), f"not installed: {self.target}\n")
            self.assertFalse(self.directory.exists())
            install_pi(str(self.directory))
            for content, status in ((pi_extension(), "installed"),
                                    (managed(b"// older version\n"), "installed (update available)"),
                                    (b"personal extension", "conflict (unowned or edited file)")):
                with self.subTest(status=status):
                    self.target.write_bytes(content)
                    timestamp = self.target.stat().st_mtime_ns
                    stdout.seek(0)
                    stdout.truncate()
                    self.assertEqual(main(["pi", "status", "--agent-dir", str(self.directory)]), 0)
                    self.assertEqual(stdout.getvalue(), f"{status}: {self.target}\n")
                    self.assertEqual(self.target.read_bytes(), content)
                    self.assertEqual(self.target.stat().st_mtime_ns, timestamp)
            tmux.assert_not_called()

    def test_symlinked_roots_and_ancestors_support_full_lifecycle(self):
        self.directory.mkdir(parents=True)
        for nested in (False, True):
            with self.subTest(nested=nested):
                actual = self.directory / f"actual-{nested}"
                actual.mkdir()
                linked = self.directory / f"linked-{nested}"
                linked.symlink_to(actual, target_is_directory=True)
                root = linked / "config" / "agent" if nested else linked
                real_root = actual / "config" / "agent" if nested else actual
                target = real_root / "extensions" / PI_FILENAME
                inode = linked.lstat().st_ino
                self.assertEqual(pi_status(str(root))[0], "not installed")
                self.assertIn("Not installed:", uninstall_pi(str(root)))
                self.assertEqual(list(actual.iterdir()), [])
                install_pi(str(root))
                self.assertEqual(pi_status(str(root))[0], "installed")
                timestamp = target.stat().st_mtime_ns
                self.assertIn("Already installed:", install_pi(str(root)))
                self.assertEqual(target.stat().st_mtime_ns, timestamp)
                target.write_bytes(managed(b"// older integration\n"))
                self.assertEqual(pi_status(str(root))[0], "installed (update available)")
                install_pi(str(root))
                self.assertEqual(target.read_bytes(), pi_extension())
                extra = real_root / "personal-settings.json"
                extra.write_text('{"keep": true}')
                uninstall_pi(str(root))
                self.assertEqual(pi_status(str(root))[0], "not installed")
                self.assertEqual(extra.read_text(), '{"keep": true}')
                self.assertTrue(linked.is_symlink())
                self.assertEqual(linked.readlink(), actual)
                self.assertEqual(linked.lstat().st_ino, inode)

    def test_symlinked_extensions_directory_is_preserved(self):
        actual = self.directory / "actual-extensions"
        actual.mkdir(parents=True)
        self.target.parent.symlink_to(actual, target_is_directory=True)
        inode = self.target.parent.lstat().st_ino
        extra = actual / "personal-file"
        extra.write_text("keep")
        install_pi(str(self.directory))
        self.assertEqual(pi_status(str(self.directory))[0], "installed")
        self.assertEqual((actual / PI_FILENAME).read_bytes(), pi_extension())
        uninstall_pi(str(self.directory))
        self.assertFalse((actual / PI_FILENAME).exists())
        self.assertEqual(extra.read_text(), "keep")
        self.assertEqual(self.target.parent.readlink(), actual)
        self.assertEqual(self.target.parent.lstat().st_ino, inode)

    def test_managed_symlinks_and_edited_files_through_linked_roots_are_preserved(self):
        install_pi(str(self.directory))
        linked = self.directory.parent / "linked-root"
        linked.symlink_to(self.directory, target_is_directory=True)
        content = self.target.read_bytes() + b"\ncustom edit\n"
        self.target.write_bytes(content)
        for operation in (install_pi, uninstall_pi):
            with self.assertRaisesRegex(WorkmuxError, "unowned or edited"):
                operation(str(linked))
        self.assertEqual(pi_status(str(linked))[0], "conflict (unowned or edited file)")
        self.assertEqual(self.target.read_bytes(), content)
        self.target.unlink()
        other = self.directory / "outside.ts"
        for dangling in (False, True):
            with self.subTest(dangling=dangling):
                if not dangling:
                    other.write_bytes(pi_extension())
                else:
                    other.unlink()
                self.target.symlink_to(other)
                for operation in (install_pi, uninstall_pi):
                    with self.assertRaisesRegex(WorkmuxError, "symlink"):
                        operation(str(linked))
                self.assertEqual(pi_status(str(linked))[0], "conflict (symlink)")
                self.assertTrue(self.target.is_symlink())
                if not dangling:
                    self.assertEqual(other.read_bytes(), pi_extension())
                self.target.unlink()
        self.assertTrue(linked.is_symlink())

    def test_only_pi_integration_is_bundled(self):
        resources = files("workmux").joinpath("resources")
        self.assertEqual({resource.name for resource in resources.iterdir() if resource.is_file()}, {"pi-notify.ts"})

    def node_for_extension(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node 24+ is needed to test the TypeScript extension without dependencies")
        version = subprocess.run([node, "--version"], capture_output=True, text=True, check=True)
        if int(version.stdout.strip().lstrip("v").split(".")[0]) < 24:
            self.skipTest("Node 24+ is needed for native TypeScript loading")
        return node

    @unittest.skipUnless(sys.platform in ("linux", "darwin") and shutil.which("tmux"),
                         "tmux and process identity required")
    def test_installed_extension_publishes_to_real_host(self):
        node = self.node_for_extension()
        launcher = shutil.which("workmux")
        self.assertIsNotNone(launcher, "run via scripts/check.sh with the test launcher on PATH")
        install_pi(str(self.directory))
        script = Path(__file__).with_name("pi-publisher-real.test.mjs")
        result = subprocess.run([node, str(script), str(self.target), os.path.abspath(launcher)],
                                cwd=self.directory, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)

    def test_bundled_typescript_extension(self):
        node = self.node_for_extension()
        install_pi(str(self.directory))
        for fixture in ("pi-notify.test.mjs", "pi-publisher.test.mjs", "pi-reload.test.mjs",
                        "pi-restart.test.mjs", "pi-team-prompts.test.mjs", "pi-context.test.mjs"):
            with self.subTest(fixture=fixture):
                if fixture not in ("pi-notify.test.mjs", "pi-publisher.test.mjs") and not shutil.which("tmux"):
                    self.skipTest("tmux is needed to test Pi's tmux integration")
                script = Path(__file__).with_name(fixture)
                result = subprocess.run([node, str(script), str(self.target)], cwd=self.directory,
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("PASS", result.stdout)
