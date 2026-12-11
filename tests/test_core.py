import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from workmux.cli import main, resolve_session
from workmux.core import (Pane, Tmux, WorkmuxError, Session, sidebar_width, tmux_argument,
                          validate_directory, validate_name)
from workmux.sidebar import visible_offset
from workmux.team_worker import REFUSED, SPAWN, _launch, main as worker_main
from workmux.teams import TeamRegistrationError, TeamStart, _Slot, _named_pi_args, _resolve_launch


class RetileTests(unittest.TestCase):
    def setUp(self):
        self.tmux = Tmux()
        self.sidebar = Pane("%0", "$0", "@0", True, False, 36, 120, False, "/tmp")
        self.content = Pane("%1", "$0", "@0", False, True, 41, 120, False, "/tmp")
        self.other = Pane("%2", "$0", "@0", False, False, 41, 120, False, "/tmp")
        self.tmux.pane = Mock(return_value=self.content)
        self.tmux.require_session = Mock()
        self.tmux.panes = Mock(return_value=[self.sidebar, self.content, self.other])
        self.tmux.run = Mock(side_effect=lambda *args: {
            "@workmux-pane-order": "%2 %1", "@workmux-layout": "even-horizontal",
            "#{window_width} #{window_height}": "120 40",
            "#{main-pane-width}": "50%", "#{main-pane-height}": "50%",
        }[args[-1]])
        self.tmux._apply_layout = Mock()

    def test_immediate_success_does_not_delay(self):
        with patch("workmux.core.time.sleep") as sleep:
            self.tmux.retile("%1", "even-horizontal")
        sleep.assert_not_called()
        self.tmux.pane.assert_called_once_with("%1")
        self.tmux.panes.assert_called_once_with("@0")
        self.tmux._apply_layout.assert_called_once()
        self.assertEqual(self.tmux._apply_layout.call_args.args[2].pane_ids(), ["%0", "%2", "%1"])

    def test_wrong_count_rebuilds_entire_retile_after_delay(self):
        events = []
        updated = Pane("%1", "$0", "@0", False, False, 60, 150, True, "/tmp", 28)
        created = Pane("%3", "$0", "@0", False, True, 60, 150, True, "/tmp", 28)
        snapshots = [[self.sidebar, self.content, self.other], [self.other, self.sidebar, updated, created]]
        sources = iter([self.content, updated])

        def pane(target):
            events.append("snapshot")
            return next(sources)

        def apply(*args):
            events.append("apply")
            if events.count("apply") == 1:
                raise WorkmuxError("have 4 panes but need 3: rejected layout")

        self.tmux.pane.side_effect = pane
        self.tmux.panes.side_effect = snapshots
        self.tmux.run.side_effect = [
            "%2 %1", "even-horizontal", "120 40", "50%", "50%",
            "main-horizontal", "150 50", "60%", "40%",
        ]
        self.tmux._apply_layout.side_effect = apply
        with patch("workmux.core.time.sleep", side_effect=lambda delay: events.append(("sleep", delay))):
            self.tmux.retile("%1", "next")
        self.assertEqual(events, ["snapshot", "apply", ("sleep", 0.05), "snapshot", "apply"])
        first, second = self.tmux._apply_layout.call_args_list
        self.assertIs(first.args[0], self.content)
        self.assertIs(second.args[0], updated)
        self.assertIs(first.args[1], snapshots[0])
        self.assertIs(second.args[1], snapshots[1])
        self.assertEqual(first.args[2].pane_ids(), ["%0", "%2", "%1"])
        self.assertEqual(second.args[2].pane_ids(), ["%0", "%1", "%3", "%2"])
        self.assertEqual((second.args[2].width, second.args[2].height), (150, 50))
        self.assertEqual(second.args[2].children[0].width, 28)
        self.assertEqual(second.args[2].children[1].children[-1].height, 19)
        self.assertEqual((first.args[8], second.args[8]), ("even-vertical", "main-horizontal-mirrored"))
        self.assertEqual(second.args[-1], "%2 %1 %3")
        self.assertEqual(self.tmux.require_session.call_count, 2)
        self.assertEqual(self.tmux.run.call_count, 9)

    def test_retry_filters_removed_panes_and_appends_new_panes_to_logical_order(self):
        created = Pane("%3", "$0", "@0", False, False, 41, 120, False, "/tmp")
        self.tmux.panes.side_effect = [
            [self.sidebar, self.content, self.other], [created, self.sidebar, self.content],
        ]
        self.tmux._apply_layout.side_effect = [WorkmuxError("have 4 panes but need 3: rejected layout"), None]
        with patch("workmux.core.time.sleep"):
            self.tmux.retile("%1", "even-horizontal")
        self.assertEqual(self.tmux._apply_layout.call_args.args[2].pane_ids(), ["%0", "%1", "%3"])
        self.assertEqual(self.tmux._apply_layout.call_args.args[-1], "%1 %3")

    def test_three_rejections_exhaust_with_exactly_two_delays(self):
        rejection = WorkmuxError("have 4 panes but need 2: rejected layout")
        self.tmux._apply_layout.side_effect = rejection
        with patch("workmux.core.time.sleep") as sleep:
            with self.assertRaisesRegex(WorkmuxError, "after 3 attempts.*have 4 panes but need 2") as error:
                self.tmux.retile("%1", "even-horizontal")
        self.assertEqual([call.args for call in sleep.call_args_list], [(0.05,), (0.05,)])
        self.assertEqual(self.tmux.pane.call_count, 3)
        self.assertEqual(self.tmux.panes.call_count, 3)
        self.assertEqual(self.tmux._apply_layout.call_count, 3)
        self.assertIs(error.exception.__cause__, rejection)

    def test_unrelated_apply_errors_surface_without_retry(self):
        for message in ("invalid layout", "can't find pane: %1", "have 4 panes but need 3",
                        "command failed: have 4 panes but need 3: rejected layout",
                        "Panes changed while arranging the layout. Retry the operation."):
            with self.subTest(message=message):
                self.tmux._apply_layout.reset_mock()
                error = WorkmuxError(message)
                self.tmux._apply_layout.side_effect = error
                with patch("workmux.core.time.sleep") as sleep:
                    with self.assertRaises(WorkmuxError) as caught:
                        self.tmux.retile("%1", "even-horizontal")
                self.assertIs(caught.exception, error)
                self.tmux._apply_layout.assert_called_once()
                sleep.assert_not_called()

    def test_missing_sidebar_is_not_retried(self):
        self.tmux.panes.return_value = [self.content, self.other]
        with patch("workmux.core.time.sleep") as sleep:
            with self.assertRaisesRegex(WorkmuxError, "exactly one sidebar"):
                self.tmux.retile("%1", "even-horizontal")
        sleep.assert_not_called()
        self.tmux.panes.assert_called_once_with("@0")
        self.tmux._apply_layout.assert_not_called()

    def test_missing_sidebar_after_rejection_stops_without_another_retry(self):
        self.tmux.panes.side_effect = [
            [self.sidebar, self.content, self.other], [self.content, self.other],
        ]
        self.tmux._apply_layout.side_effect = WorkmuxError("have 4 panes but need 3: rejected layout")
        with patch("workmux.core.time.sleep") as sleep:
            with self.assertRaisesRegex(WorkmuxError, "exactly one sidebar"):
                self.tmux.retile("%1", "even-horizontal")
        sleep.assert_called_once_with(0.05)
        self.assertEqual(self.tmux.panes.call_count, 2)
        self.tmux._apply_layout.assert_called_once()

    def test_balance_remains_a_single_separate_operation(self):
        with patch.object(self.tmux, "balance") as balance, patch("workmux.core.time.sleep") as sleep:
            self.tmux.retile("%1", "balance")
        balance.assert_called_once_with("%1")
        self.tmux.pane.assert_not_called()
        self.tmux._apply_layout.assert_not_called()
        sleep.assert_not_called()


class InputTests(unittest.TestCase):
    def test_names_allow_spaces_and_slashes_but_reject_tmux_and_shell_syntax(self):
        for name in ("project-a", "My Project", "123", "a_b", "owner/project", "My Projects/123_project",
                     "a" * 31 + "/" + "b" * 32):
            self.assertEqual(validate_name(name), name)
        for name in ("", "-a", "/project", "a.b", "a:b", "a;touch x", "a\nb", "a\tb", "a" * 65,
                     "owner/project.v2", "owner/project:name", "a" * 32 + "/" + "b" * 32):
            with self.subTest(name=name), self.assertRaises(WorkmuxError):
                validate_name(name)

    def test_directory_validation_resolves_paths_and_rejects_non_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(validate_directory(directory), str(Path(directory).resolve()))
            for path in (str(Path(directory) / "missing"), str(Path(directory) / "file")):
                if path.endswith("file"):
                    Path(path).touch()
                with self.assertRaises(WorkmuxError):
                    validate_directory(path)
            tabbed = Path(directory) / "bad\tname"
            tabbed.mkdir()
            with self.assertRaises(WorkmuxError):
                validate_directory(str(tabbed))

    def test_native_tmux_arguments_escape_only_trailing_semicolons(self):
        for value, expected in [('path space; middle', 'path space; middle'),
                                ('name;', 'name\\;'), (';', '\\;'), ('normal', 'normal')]:
            self.assertEqual(tmux_argument(value), expected)

    def test_sidebar_width_keeps_room_for_content(self):
        for width in range(25, 501):
            self.assertLessEqual(sidebar_width(width), 36)
            self.assertGreaterEqual(width - sidebar_width(width), 20)
        self.assertEqual(sidebar_width(120), 36)
        self.assertEqual(sidebar_width(56), 36)
        self.assertEqual(sidebar_width(40), 20)
        self.assertEqual(sidebar_width(30), 10)
        self.assertEqual(sidebar_width(120, 48), 48)
        self.assertEqual(sidebar_width(50, 48), 30)
        self.assertEqual(sidebar_width(120, 2), 4)

    def test_scroll_offset_always_keeps_selected_row_visible(self):
        for rows in range(1, 20):
            for index in range(100):
                for offset in (0, 5, 30, 99):
                    result = visible_offset(index, offset, rows)
                    self.assertLessEqual(result, index)
                    self.assertLess(index, result + rows)

    def test_private_tmux_executable_does_not_require_path_changes(self):
        executable = "/private package/bin/tmux"
        environment = {"PATH": "/user/profile/bin"}
        with patch.dict(os.environ, environment, clear=True), \
                patch("workmux.core.TMUX_EXECUTABLE", executable), \
                patch("workmux.core.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout="ok\n", stderr="")
            self.assertEqual(Tmux(socket="/tmp/private").run("list-sessions"), "ok")
            self.assertEqual(run.call_args.args[0][:3], [executable, "-S", "/tmp/private"])
            self.assertEqual(dict(os.environ), environment)

    def test_session_new_attach_uses_the_selected_server_and_private_tmux_executable(self):
        executable = "/private package/bin/tmux"
        environment = {"PATH": "/user/profile/bin"}
        socket = "/tmp/private socket"
        with patch.dict(os.environ, environment, clear=True), \
                patch.object(Tmux, "new_session", return_value="$9") as create, \
                patch("workmux.cli.TMUX_EXECUTABLE", executable), \
                patch("workmux.cli.subprocess.call", return_value=7) as call, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(main(["--socket", socket, "session", "new", "demo", "--attach"]), 7)
            create.assert_called_once_with("demo", ".", create_directory=False, reuse_existing=False)
            call.assert_called_once_with([executable, "-S", socket, "attach-session", "-t", "$9"])
            self.assertEqual(stdout.getvalue(), "$9\n")
            self.assertEqual(dict(os.environ), environment)

    def test_session_new_attach_inside_tmux_does_not_create_a_session(self):
        with patch.dict(os.environ, {"TMUX": "/tmp/current,123,0"}, clear=True), \
                patch("workmux.cli.Tmux") as tmux, \
                patch("workmux.cli.subprocess.call") as call, \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(main(["session", "new", "demo", "--attach"]), 1)
            self.assertIn("Use --attach only from outside tmux.", stderr.getvalue())
            tmux.return_value.new_session.assert_not_called()
            call.assert_not_called()

    def test_helper_preserves_shell_arguments(self):
        tmux = Tmux(socket="/tmp/socket ' with spaces")
        command = shlex.split(tmux.helper("window", "new", "my window"))
        self.assertEqual(command[-5:], ["--socket", tmux.socket, "window", "new", "my window"])

    def test_helper_uses_the_module_without_checkout_launcher(self):
        with patch("workmux.core.__file__", "/tmp/installed/site-packages/workmux/core.py"), \
                patch("workmux.core.importlib.util.find_spec", return_value=None):
            command = shlex.split(Tmux().helper("--help"))
        self.assertEqual(command[:2], ["env", "PYTHONPATH=/tmp/installed/site-packages"])
        self.assertEqual(command[3:5], ["-m", "workmux"])
        self.assertNotIn("bin/workmux", " ".join(command))

    def test_helper_preserves_split_dependency_paths_and_deduplicates_them(self):
        for roots in (("/tmp/parser ' $;", "/tmp/grammar space"), ("/tmp/shared", "/tmp/shared")):
            with self.subTest(roots=roots), \
                    patch("workmux.core.__file__", "/tmp/app/workmux/core.py"), \
                    patch("workmux.core.importlib.util.find_spec", side_effect=[
                        Mock(origin=f"{roots[0]}/tree_sitter/__init__.py"),
                        Mock(origin=f"{roots[1]}/tree_sitter_tmux/__init__.py"),
                    ]) as find_spec:
                command = shlex.split(Tmux().helper("--help"))
                self.assertEqual(command[1], "PYTHONPATH=" + os.pathsep.join(dict.fromkeys(["/tmp/app", *roots])))
                self.assertEqual([call.args[0] for call in find_spec.call_args_list],
                                 ["tree_sitter", "tree_sitter_tmux"])

    def test_module_helper_runs_outside_checkout_with_no_pythonpath(self):
        environment = dict(os.environ)
        environment.pop("PYTHONPATH", None)
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(shlex.split(Tmux().helper("--help")), cwd=directory,
                                    env=environment, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Session sidebar", result.stdout)

    def test_portable_helpers_use_the_entrypoint_and_quote_arguments(self):
        command = shlex.split(Tmux(socket="/tmp/socket ' with spaces").helper("window", "new", portable=True))
        self.assertEqual(command, ["workmux", "--socket", "/tmp/socket ' with spaces", "window", "new"])

    def test_config_contains_no_python_or_installation_paths(self):
        with patch("workmux.core.__file__", "/nix/store/example/site-packages/workmux/core.py"):
            config = Tmux()._default_config()
        for output in (config,):
            self.assertNotIn("/nix/store", output)
            self.assertNotIn("PYTHONPATH", output)
            self.assertNotIn("python", output)
            self.assertIn('run-shell -b "workmux --server workmux ', output)

    def test_panes_are_read_in_one_snapshot_without_individual_id_lookups(self):
        output = ("%1\t$0\t@0\t1\t0\t24\t120\t0\t/tmp\t28\t2\n"
                  "%2\t$0\t@0\t\t1\t95\t120\t0\t/tmp\t28\t2")
        tmux = Tmux()
        with patch.object(tmux, "run", return_value=output) as run:
            panes = tmux.panes("@0")
        self.assertEqual([pane.id for pane in panes], ["%1", "%2"])
        self.assertTrue(panes[0].sidebar)
        self.assertTrue(panes[1].active)
        self.assertEqual(panes[0].preferred_sidebar_width, 28)
        self.assertEqual(panes[0].window_panes, 2)
        run.assert_called_once_with("list-panes", "-t", "@0", "-F", tmux._pane_format())

    def test_width_repair_already_knows_when_sidebar_is_the_only_pane(self):
        tmux = Tmux()
        output = "%1\t$0\t@0\t1\t1\t120\t120\t0\t/tmp\t\t1"
        with patch.object(tmux, "run", return_value=output) as run:
            pane = tmux.repair_width("%1")
        self.assertEqual((pane.width, pane.window_panes), (120, 1))
        run.assert_called_once_with("display-message", "-p", "-t", "%1", tmux._pane_format())

    def test_selecting_an_explicit_agent_pane_skips_the_global_activity_scan(self):
        tmux = Tmux()
        sidebar = Pane('%0', '$0', '@0', True, True, 36, 120, False, '/tmp')
        content = Pane('%1', '$0', '@0', False, False, 83, 120, False, '/tmp')
        with patch.object(tmux, 'require_session'), patch.object(tmux, 'pane', return_value=sidebar), \
                patch.object(tmux, 'panes', return_value=[sidebar, content]), \
                patch.object(tmux, 'attention_windows') as activity, patch.object(tmux, 'run') as run:
            tmux.select_window('$0', '@0', '%0', 'client', destination_pane='%1')
        activity.assert_not_called()
        run.assert_any_call('select-pane', '-t', '%1')

    def test_session_resolution_by_id_or_name(self):
        with patch.object(Tmux, "sessions", return_value=[
            Session("$4", "demo-session", "/tmp"),
        ]):
            for target in ("$4", "demo-session"):
                self.assertEqual(resolve_session(Tmux(), target), "$4")
            for target in ("demo", "missing"):
                with self.assertRaises(WorkmuxError):
                    resolve_session(Tmux(), target)

    def test_cli_error_is_actionable(self):
        with patch("sys.stderr", new_callable=io.StringIO) as stderr, patch.dict("os.environ", {}, clear=True):
            self.assertEqual(main(["split", "right"]), 1)
            self.assertIn("--pane", stderr.getvalue())

    def test_missing_tmux_is_reported(self):
        with patch("subprocess.run", side_effect=FileNotFoundError):
            with self.assertRaisesRegex(WorkmuxError, "Install tmux 3.8 or newer"):
                Tmux().run("list-sessions")

    def test_permission_errors_are_not_treated_as_an_empty_server(self):
        result = subprocess.CompletedProcess([], 1, "", "error connecting to socket (Permission denied)")
        with patch("subprocess.run", return_value=result):
            with self.assertRaisesRegex(WorkmuxError, "Permission denied"):
                Tmux().sessions()

    def test_config_and_configure_are_no_longer_public_commands(self):
        for command in ("config", "configure"):
            with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit) as error:
                main([command])
            self.assertEqual(error.exception.code, 2)

    def test_standalone_attach_is_not_a_command(self):
        with patch("workmux.cli.Tmux") as tmux, patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as error:
                main(["attach"])
            self.assertEqual(error.exception.code, 2)
            tmux.assert_not_called()

    def test_missing_parser_dependency_has_installation_guidance(self):
        error = ModuleNotFoundError("No module", name="tree_sitter")
        with patch("workmux.cli.Tmux") as tmux, patch("sys.stderr", new_callable=io.StringIO) as stderr:
            tmux.return_value.enable.side_effect = error
            self.assertEqual(main(["enable", "--pane", "%1"]), 1)
            self.assertIn("dependencies", stderr.getvalue())

    def test_cli_infers_socket_from_tmux_environment(self):
        with patch.dict(os.environ, {"TMUX": "/tmp/socket,with,commas,1234,0", "TMUX_PANE": "%3"}):
            with patch("workmux.cli.Tmux") as tmux:
                tmux.return_value.enable.return_value.warnings = ()
                self.assertEqual(main(["enable"]), 0)
                tmux.assert_called_once_with(server="workmux", socket="/tmp/socket,with,commas")
                tmux.return_value.enable.assert_called_once_with("%3", None)

    def test_explicit_server_wins_over_tmux_environment(self):
        with patch.dict(os.environ, {"TMUX": "/tmp/wrong,1234,0", "TMUX_PANE": "%3"}):
            with patch("workmux.cli.Tmux") as tmux:
                tmux.return_value.enable.return_value.warnings = ()
                self.assertEqual(main(["--server", "chosen", "enable"]), 0)
                tmux.assert_called_once_with(server="chosen", socket=None)

    def test_team_default_pi_name_respects_explicit_names_and_existing_sessions(self):
        for args in (("--name", "explicit name"), ("-n", "explicit name"),
                     ("--continue",), ("-c",), ("--resume",), ("-r",),
                     ("--session", "existing-session.jsonl"), ("--session-id", "existing-id"),
                     ("--session-id", "existing-id", "--session-id"), ("--resume", "-n", "explicit rename"),
                     ("--append-system-prompt", "--agent-dir", "/tmp/agent", "--model", "--resume"),
                     ("--append-system-prompt", "--", "--agent-dir", "--resume")):
            with self.subTest(args=args):
                self.assertEqual(_named_pi_args("Task name", args), args)

    def test_team_default_pi_name_does_not_mistake_values_or_messages_for_options(self):
        name = "Review paths with spaces; $'{}"
        for args in ((), ("--append-system-prompt", "--resume"), ("--system-prompt", "-n"),
                     ("--", "--session", "prompt"), ("--fork", "original-session.jsonl"),
                     ("--fork", "original-session.jsonl", "--session-id", "new-copy"),
                     ("--session-id", "new-copy", "--fork", "original-session.jsonl", "--fork")):
            with self.subTest(args=args):
                self.assertEqual(_named_pi_args(name, args), ("--name", name, *args))
        for name in ("--", "--agent-dir", "--offline"):
            with self.subTest(name=name):
                self.assertEqual(_named_pi_args(name, ()), ("--name", " " + name))

    def test_plain_worker_ownership_handshake_does_not_require_procfs(self):
        token = 'a' * 32 + '.' + 'b' * 32
        for operation, expected in (('pi', 0), ('launch', REFUSED)):
            with self.subTest(operation=operation), \
                    patch.dict(os.environ, {SPAWN: token, 'TMUX': '/tmp/private,1,0', 'TMUX_PANE': '%2'}, clear=True), \
                    patch('sys.argv', ['team_worker.py', token, '/private/tmux', '@1', operation, 'payload']), \
                    patch('workmux.team_worker.process_stat', return_value=None), \
                    patch('workmux.team_worker.subprocess.run', return_value=subprocess.CompletedProcess([], 0, 'owned\n', '')) as run, \
                    patch('workmux.team_worker._launch', return_value=0) as launch:
                self.assertEqual(worker_main(), expected)
                self.assertNotIn(SPAWN, os.environ)
                if operation == 'pi':
                    launch.assert_called_once_with('payload')
                    self.assertIn("@workmux_team_start ''", run.call_args.args[0][-1])
                else:
                    launch.assert_not_called()
                    run.assert_not_called()

    def test_plain_status_uses_portable_session_identity_without_procfs(self):
        token = 'a' * 32
        with patch('workmux.teams.sys.platform', 'darwin'), \
                patch('workmux.teams.process_details', side_effect=AssertionError('no procfs on this platform')), \
                patch('workmux.teams.os.getsid', return_value=123) as getsid:
            self.assertEqual(_Slot('123', token, token + ':456').pid(), 456)
            getsid.assert_called_once_with(456)

    def test_team_reset_uses_calling_pane_and_its_socket(self):
        socket = "/tmp/socket,with,commas"
        pair = '{"teammate 1": 172, "teammate 2": 173}'
        with patch.dict(os.environ, {"TMUX": f"{socket},1234,0", "TMUX_PANE": "%3"}, clear=True), \
                patch("workmux.cli.Tmux") as tmux, patch("workmux.teams.reset_team", return_value=pair) as reset, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            tmux.return_value.run.return_value = "1234"
            pi_args = ("--profile", "Pi value;", "", "--", "last")
            self.assertEqual(main(["--socket", socket, "team", "reset", "--profile", "phase ; two",
                                   "Design startup checks", "--", *pi_args]), 0)
            tmux.assert_called_once_with(socket=socket, start_server=False)
            tmux.return_value.run.assert_called_once_with("display-message", "-p", "-t", "%3", "#{pid}")
            reset.assert_called_once_with(tmux.return_value, "%3", "phase ; two", "Design startup checks",
                                          pi_args=pi_args)
            self.assertEqual(stdout.getvalue(), pair + "\n")

    def test_team_reset_without_profile_uses_plain_pi_and_passes_only_current_arguments(self):
        pair = '{"teammate 1": 172, "teammate 2": 173}'
        with patch.dict(os.environ, {"TMUX": "/tmp/current,1234,0", "TMUX_PANE": "%3"}, clear=True), \
                patch("workmux.cli.Tmux") as tmux, patch("workmux.teams.reset_team", return_value=pair) as reset, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            tmux.return_value.run.return_value = "1234"
            pi_args = ("--name", "Both workers", "", ";", "--", "literal prompt")
            self.assertEqual(main(["team", "reset", "Plain phase", "--", *pi_args]), 0)
            reset.assert_called_once_with(tmux.return_value, "%3", None, "Plain phase", pi_args=pi_args)
            self.assertEqual(stdout.getvalue(), pair + "\n")

    def test_team_reset_rejects_other_servers_and_missing_pane_context(self):
        environment = {"TMUX": "/tmp/current,1234,0", "TMUX_PANE": "%3"}
        for env, flags in (({}, []), ({"TMUX": environment["TMUX"]}, []),
                           ({**environment, "TMUX_PANE": "3"}, []),
                           ({**environment, "TMUX": "/tmp/current"}, []),
                           (environment, ["--server", "other"]),
                           (environment, ["--socket", "/tmp/other"])):
            with self.subTest(env=env, flags=flags), patch.dict(os.environ, env, clear=True), \
                    patch("workmux.cli.Tmux") as tmux, patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertEqual(main([*flags, "team", "reset", "--profile", "implementation", "Build checks"]), 1)
                self.assertIn("lead pane", stderr.getvalue())
                tmux.assert_not_called()

    def test_team_reset_rejects_a_replaced_server_at_the_same_socket(self):
        with patch.dict(os.environ, {"TMUX": "/tmp/current,1234,0", "TMUX_PANE": "%3"}, clear=True), \
                patch("workmux.cli.Tmux") as tmux, patch("workmux.teams.reset_team") as reset, \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            tmux.return_value.run.return_value = "5678"
            self.assertEqual(main(["team", "reset", "--profile", "implementation", "Build checks"]), 1)
            self.assertIn("server for the lead pane has changed", stderr.getvalue())
            reset.assert_not_called()

    def test_team_new_rejects_another_server_or_stale_pane_context(self):
        with patch.dict(os.environ, {"TMUX": "/tmp/current,1234,0", "TMUX_PANE": "%3"}, clear=True), \
                patch("workmux.cli.Tmux") as tmux, patch("workmux.teams.new_team") as new, \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(main(["--server", "other", "team", "new", "Review session startup"]), 1)
            self.assertIn("Omit --server and --socket", stderr.getvalue())
            tmux.assert_not_called()
            tmux.return_value.run.return_value = "5678"
            self.assertEqual(main(["team", "new", "Review session startup"]), 1)
            self.assertIn("server for a workmux pane has changed", stderr.getvalue())
            new.assert_not_called()

    def test_team_new_and_reset_require_nonempty_names_and_separated_pi_arguments(self):
        for options in (["new"], ["reset"], ["reset", "--profile", "phase"]):
            for trailing, diagnostic in (([], "nonempty"), ([""], "nonempty"), ([" \t"], "nonempty"),
                                         (["Work name", "prompt"], "put Pi arguments after --"),
                                         (["Work name", "--profile", "other"], "put Pi arguments after --")):
                with self.subTest(options=options, trailing=trailing), patch("workmux.cli.Tmux") as tmux, \
                        patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    with self.assertRaises(SystemExit) as error:
                        main(["team", *options, *trailing])
                    self.assertEqual(error.exception.code, 2)
                    self.assertIn(diagnostic, stderr.getvalue())
                    tmux.assert_not_called()

    def test_team_new_rejects_removed_options(self):
        for options in (["--launcher", "value"], ["--wait-for-master"], ["--wait-for-pid"], ["--select"], ["--json"]):
            for trailing in ((*options, "Task name"), ("Task name", *options)):
                with self.subTest(trailing=trailing), patch("workmux.cli.Tmux") as tmux, \
                        patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    with self.assertRaises(SystemExit) as error:
                        main(["team", "new", "--profile", "lead", *trailing])
                    self.assertEqual(error.exception.code, 2)
                    self.assertIn("unrecognized arguments:", stderr.getvalue())
                    tmux.assert_not_called()

    def test_team_new_returns_a_json_handle_and_passes_lead_arguments(self):
        with patch.dict(os.environ, {"TMUX": "/tmp/current,1234,0", "TMUX_PANE": "%3"}, clear=True), \
                patch("workmux.cli.Tmux") as tmux, patch("workmux.teams.new_team", return_value=TeamStart("@42", "%9", 174)) as new, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout, \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            tmux.return_value.run.return_value = "1234"
            pi_args = ("--name", "Initial design; $'{}", "--", "literal prompt", "")
            self.assertEqual(main(["team", "new", "--profile", "lead", "Initial design", "--", *pi_args]), 0)
            new.assert_called_once_with(tmux.return_value, "%3", "Initial design", profile="lead", pi_args=pi_args)
            self.assertEqual(json.loads(stdout.getvalue()), {"window_id": "@42", "lead_pane_id": "%9", "lead_pid": 174})
            self.assertEqual(len(stdout.getvalue().splitlines()), 1)
            self.assertEqual(stderr.getvalue(), "")

    def test_team_new_returns_a_null_pid_handle_only_after_setup(self):
        handle = TeamStart("@42", "%9")
        for startup_error, expected_handle in (
            (TeamRegistrationError(handle, "registration wait expired"),
             {"window_id": "@42", "lead_pane_id": "%9", "lead_pid": None}),
            (WorkmuxError("setup did not complete"), None),
        ):
            with self.subTest(startup_error=startup_error), \
                    patch.dict(os.environ, {"TMUX": "/tmp/current,1234,0", "TMUX_PANE": "%3"}, clear=True), \
                    patch("workmux.cli.Tmux") as tmux, patch("workmux.teams.new_team", side_effect=startup_error), \
                    patch("sys.stdout", new_callable=io.StringIO) as stdout, \
                    patch("sys.stderr", new_callable=io.StringIO) as stderr:
                tmux.return_value.run.return_value = "1234"
                self.assertEqual(main(["team", "new", "Initial design"]), 1)
                if expected_handle is None:
                    self.assertEqual(stdout.getvalue(), "")
                else:
                    self.assertEqual(json.loads(stdout.getvalue()), expected_handle)
                    self.assertEqual(len(stdout.getvalue().splitlines()), 1)
                self.assertIn(str(startup_error), stderr.getvalue())

    def test_team_status_passes_a_window_id_without_a_source_pane(self):
        with patch.dict(os.environ, {}, clear=True), patch("workmux.cli.Tmux") as tmux, \
                patch("workmux.teams.team_status", return_value="null") as status, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout:
            self.assertEqual(main(["--socket", "/tmp/test-socket", "team", "status", "--window", "@42", "--json"]), 0)
            tmux.assert_called_once_with(server="workmux", socket="/tmp/test-socket")
            status.assert_called_once_with(tmux.return_value, None, window="@42", as_json=True)
            self.assertEqual(stdout.getvalue(), "null\n")

    def test_team_kill_uses_one_native_call_to_target_the_source_pane(self):
        socket = "/tmp/socket,with,commas"
        with patch.dict(os.environ, {"TMUX": f"{socket},1234,0", "TMUX_PANE": "%3"}, clear=True), \
                patch("workmux.cli.Tmux") as tmux, \
                patch("sys.stdout", new_callable=io.StringIO) as stdout, \
                patch("sys.stderr", new_callable=io.StringIO) as stderr:
            self.assertEqual(main(["team", "kill"]), 0)
            tmux.assert_called_once_with(server="workmux", socket=socket, start_server=False)
            tmux.return_value.run.assert_called_once_with("kill-window", "-t", "%3")
            self.assertEqual((stdout.getvalue(), stderr.getvalue()), ("", ""))

    def test_team_kill_targets_a_window_id_directly_without_a_source_pane(self):
        with patch.dict(os.environ, {}, clear=True), patch("workmux.cli.Tmux") as tmux:
            self.assertEqual(main(["--socket", "/tmp/test-socket", "team", "kill", "--window", "@42"]), 0)
            tmux.assert_called_once_with(server="workmux", socket="/tmp/test-socket", start_server=False)
            tmux.return_value.run.assert_called_once_with("kill-window", "-t", "@42")

    def test_team_kill_rejects_missing_or_invalid_ids_without_calling_tmux(self):
        tmux_env = {"TMUX": "/tmp/socket,1234,0"}
        for env, flags in (({}, []), (tmux_env, []), ({"TMUX_PANE": "%3"}, []),
                           ({**tmux_env, "TMUX_PANE": "3"}, []),
                           ({**tmux_env, "TMUX_PANE": "%3;"}, []),
                           (tmux_env, ["--window", "%3"]), (tmux_env, ["--window", "42"]),
                           ({**tmux_env, "TMUX_PANE": "%3"}, ["--window", ""])):
            with self.subTest(env=env, flags=flags), patch.dict(os.environ, env, clear=True), \
                    patch("workmux.cli.Tmux") as tmux, patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertEqual(main(["team", "kill", *flags]), 1)
                self.assertTrue(stderr.getvalue())
                tmux.return_value.run.assert_not_called()

    def test_team_kill_requires_a_window_id_with_any_explicit_selector(self):
        socket = "/tmp/socket"
        env = {"TMUX": f"{socket},1234,0", "TMUX_PANE": "%3"}
        for flags, target in ((["--socket", socket], []), (["--server", "other"], []),
                              (["--socket", ""], ["--window", "@42"]),
                              (["--server", ""], ["--window", "@42"])):
            with self.subTest(flags=flags, target=target), patch.dict(os.environ, env, clear=True), \
                    patch("workmux.cli.Tmux") as tmux, patch("sys.stderr", new_callable=io.StringIO) as stderr:
                self.assertEqual(main([*flags, "team", "kill", *target]), 1)
                self.assertIn(flags[0] if target else "--window", stderr.getvalue())
                tmux.assert_not_called()

    def test_structured_profile_passes_same_argv_as_shell_profile(self):
        prompt = 'Quotes: "x"; literal $(exit 99) and $HOME\n'
        run_args = ('--name', 'My phase', '--', 'literal message')
        profile_args = ('team', 'launch', 'bwrap', '--read-only=.', '--read-write=spec with spaces/',
                        '--read-write=-other', '--', '--append-system-prompt', prompt,
                        '--agent-dir', '/var/pi', '--future-option', '42')
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / '.workmux/config.toml'
            config.parent.mkdir()
            shell_command = shlex.join(('exec', 'workmux', *profile_args)) + ' "$@"'
            config.write_text(f"""[team.profiles.shell]
command = {json.dumps(shell_command)}

[team.profiles.structured]
command = "exec workmux team launch bwrap"
read_only = ["."]
read_write = ["spec with spaces/", "-other"]

[team.profiles.structured.pi_args]
append_system_prompt = '''
{prompt}'''
agent_dir = "/var/pi"
future_option = 42
""")
            workmux = Path(directory) / 'workmux'
            workmux.write_text('#!/bin/sh\nprintf \'%s\\000\' "$@"\n')
            workmux.chmod(0o700)
            with patch.dict(os.environ, {'PATH': directory + os.pathsep + os.environ['PATH']}):
                for profile in ('shell', 'structured'):
                    with self.subTest(profile=profile):
                        launch = _resolve_launch(directory, profile, pi_args=run_args)
                        with patch('workmux.team_worker.os.chdir'), patch('workmux.team_worker.os.execv') as execute:
                            _launch(launch.payload(directory))
                        result = subprocess.run(execute.call_args.args[1], cwd=directory,
                                                check=True, capture_output=True)
                        self.assertEqual(result.stdout, b''.join(arg.encode() + b'\0' for arg in (*profile_args, *run_args)))

    def test_structured_profile_rejects_invalid_shape_or_mixed_command(self):
        bwrap = 'command = "exec workmux team launch bwrap"\n'
        for definition, diagnostic in (
            (bwrap + 'read_onyl = ["."]', 'accepts only'),
            (bwrap + 'read_only = "."', 'array of nonempty path strings'),
            (bwrap + 'read_write = [42]', 'array of nonempty path strings'),
            (bwrap + 'pi_args = "not a table"', "needs a table for 'pi_args'"),
            ('command = "exec workmux team launch bwrap --read-only=."\nread_write = ["spec/"]',
             'when using structured options'),
        ):
            with self.subTest(definition=definition), tempfile.TemporaryDirectory() as directory:
                config = Path(directory) / '.workmux/config.toml'
                config.parent.mkdir()
                config.write_text('[team.profiles.foo]\n' + definition)
                with self.assertRaisesRegex(WorkmuxError, diagnostic):
                    _resolve_launch(directory, 'foo')

    def test_team_launch_bwrap_passes_literal_pi_arguments_without_selecting_a_server(self):
        with patch("workmux.cli.Tmux") as tmux, patch("workmux.team_launch.launch_bwrap") as launch:
            self.assertEqual(main(["team", "launch", "bwrap", "--read-only=.", "--read-write", "notes path",
                                   "--read-write=src", "--", "--append-system-prompt", "literal $;"]), 0)
            launch.assert_called_once_with(["."], ["notes path", "src"], ["--append-system-prompt", "literal $;"])
            tmux.assert_not_called()
