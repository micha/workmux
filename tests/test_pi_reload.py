"""Shared fixed-operation transport, table, and popup behavior for Pi requests."""

from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

from workmux.core import Tmux, WorkmuxError
from workmux.pi_reload import (_Pane, _advertise, _popup_size, request_panes, request_popup, request_table)


class PiRequestTests(unittest.TestCase):
    def transport(self, *, replies=(), request="", capability=None):
        token = "a" * 32
        if capability is None:
            capability = token
        tmux = Mock(spec=Tmux)
        replies = iter(replies)

        def run(*args, **kwargs):
            if args[:2] == ("list-panes", "-a"):
                if "-f" in args:
                    return f"%1\tteam\t0.0\t{token}\t{capability}\t{request}"
                return next(replies, "%1\t")
            if args[0] == "if-shell":
                return "accepted" if "display-message -p accepted" in args[-1] else ""
            self.fail(f"unexpected tmux command: {args}")

        tmux.run.side_effect = run
        return tmux

    def test_only_operation_specific_exact_receipts_are_success(self):
        request_id = "b" * 32
        for action, success, other in (("reload", "applied", "restarted"), ("restart", "restarted", "applied")):
            for status in (success, other, f"{success}:123", f"{action}ing:123", "busy", "prompt", "draft"):
                with self.subTest(action=action, status=status):
                    tmux = self.transport(replies=[f"%1\t{request_id}:{status}"])
                    with patch("workmux.pi_reload.uuid4", return_value=SimpleNamespace(hex=request_id)):
                        rows = request_panes(tmux, action, timeout=0.01)
                    expected = {success: "Applied", "busy": "Skipped: busy", "prompt": "Skipped: prompt",
                                "draft": "Skipped: draft"}.get(status, "No response")
                    self.assertEqual(rows, [("team", "0.0", "%1", expected)])
                    advertisements = [call.args for call in tmux.run.call_args_list
                                      if call.args[0] == "if-shell" and "display-message -p accepted" in call.args[-1]]
                    self.assertEqual(len(advertisements), 1)
                    self.assertEqual(":restart" in advertisements[0][-1], action == "restart")
                    # Cleanup is exact-request guarded and never unsets a listener token.
                    cleanup = tmux.run.call_args_list[-1].args
                    self.assertIn(request_id, cleanup[-2])
                    self.assertNotIn("token", cleanup[-1])

    def test_restart_failure_results_are_fixed_and_reload_cannot_accept_them(self):
        request_id = "b" * 32
        statuses = {"session": "Skipped: no saved session", "branch": "Skipped: unsafe branch",
                    "launch": "Skipped: unsupported launch", "executable": "Skipped: missing executable",
                    "preflight": "Restart preflight failed", "mismatch": "Resume mismatch", "failed": "Restart failed"}
        for status, result in statuses.items():
            with self.subTest(status=status), patch("workmux.pi_reload.uuid4", return_value=SimpleNamespace(hex=request_id)):
                self.assertEqual(request_panes(self.transport(replies=[f"%1\t{request_id}:{status}"]), "restart", timeout=.01),
                                 [("team", "0.0", "%1", result)])
        with patch("workmux.pi_reload.uuid4", return_value=SimpleNamespace(hex=request_id)):
            self.assertEqual(request_panes(self.transport(replies=[f"%1\t{request_id}:session"]), timeout=.01)[0][-1],
                             "No response")

    def test_restart_requires_matching_snapshot_capability(self):
        for capability in ("", "c" * 32, "bad"):
            with self.subTest(capability=capability):
                tmux = self.transport(capability=capability)
                self.assertEqual(request_panes(tmux, "restart"), [("team", "0.0", "%1", "No restart handler")])
                tmux.run.assert_called_once()
        # Reload remains available on a reload-only listener.
        tmux = self.transport(capability="", replies=["%1\t" + "b" * 32 + ":applied"])
        with patch("workmux.pi_reload.uuid4", return_value=SimpleNamespace(hex="b" * 32)):
            self.assertEqual(request_panes(tmux)[0][-1], "Applied")

    def test_request_validation_and_cross_action_competition(self):
        future = time.time_ns() // 1_000_000 + 30000
        for action in ("reload", "restart"):
            for suffix in ("", ":restart"):
                with self.subTest(action=action, suffix=suffix):
                    tmux = self.transport(request=f"{'a' * 32}:{'b' * 32}:{future}{suffix}")
                    self.assertEqual(request_panes(tmux, action)[0][-1], "Already requested")
                    tmux.run.assert_called_once()
            for value in ("invalid", f"{'a' * 32}:{'b' * 32}:{future}:reload",
                          f"{'a' * 32}:{'b' * 32}:9999999999999999", f"{'a' * 32}:{'b' * 32}:1:restart:extra"):
                with self.subTest(action=action, request=value):
                    tmux = self.transport(request=value)
                    self.assertEqual(request_panes(tmux, action)[0][-1], "Invalid Pi request")
                    tmux.run.assert_called_once()

    def test_advertisement_rechecks_capability_listener_and_prior_mailbox(self):
        pane = _Pane("%1", "a" * 32, "a" * 32, "")
        for action in ("reload", "restart"):
            with self.subTest(action=action):
                tmux = Mock(spec=Tmux)
                tmux.run.return_value = ""
                self.assertEqual(_advertise(tmux, pane, "request", action), "Handler or request changed")
                guard = tmux.run.call_args.args[-2]
                self.assertIn("pane_current_command", guard)
                self.assertIn("@workmux-pi-reload-token", guard)
                self.assertIn("@workmux-pi-reload-request", guard)
                self.assertEqual("@workmux-pi-restart-token" in guard, action == "restart")
        tmux.run.side_effect = WorkmuxError("can't find pane: %1")
        self.assertEqual(_advertise(tmux, pane, "request", "restart"), "Pane closed")

    def test_single_batch_deadline_and_cleanup_on_poll_failure(self):
        tmux = self.transport()
        original = tmux.run.side_effect
        def run(*args, **kwargs):
            if args[0] == "list-panes" and "-f" not in args:
                raise WorkmuxError("probe failed")
            return original(*args, **kwargs)
        tmux.run.side_effect = run
        with self.assertRaisesRegex(WorkmuxError, "probe failed"):
            request_panes(tmux, "restart")
        self.assertEqual(tmux.run.call_args.args[0], "if-shell")
        self.assertNotIn("display-message -p accepted", tmux.run.call_args.args[-1])
        # A batch with several unanswered panes has one shared monotonic budget.
        tmux = self.transport()
        original = tmux.run.side_effect
        def many(*args, **kwargs):
            result = original(*args, **kwargs)
            return "\n".join(result.replace("%1", f"%{index}") for index in range(1, 5)) if args[0] == "list-panes" else result
        tmux.run.side_effect = many
        with patch("workmux.pi_reload.time.monotonic", side_effect=[0, 0, 0, 0, 0, 2]):
            self.assertEqual([row[-1] for row in request_panes(tmux, "restart", timeout=1)], ["No response"] * 4)

    def test_lost_advertisement_acknowledgment_still_cleans_up_its_exact_request(self):
        tmux = self.transport()
        original = tmux.run.side_effect
        def run(*args, **kwargs):
            if args[0] == "if-shell" and "display-message -p accepted" in args[-1]:
                raise WorkmuxError("acknowledgment lost")
            return original(*args, **kwargs)
        tmux.run.side_effect = run
        with self.assertRaisesRegex(WorkmuxError, "acknowledgment lost"):
            request_panes(tmux, "restart")
        cleanup = tmux.run.call_args.args
        self.assertEqual(cleanup[0], "if-shell")
        self.assertIn(":restart", cleanup[-2])
        self.assertNotIn("display-message -p accepted", cleanup[-1])

    def test_unknown_operation_is_rejected_without_tmux_and_empty_table_is_shared(self):
        tmux = Mock(spec=Tmux)
        with self.assertRaisesRegex(ValueError, "reload or restart"):
            request_panes(tmux, "exec")
        tmux.run.assert_not_called()
        tmux.run.return_value = ""
        for action in ("reload", "restart"):
            self.assertEqual(request_table(tmux, action), "No running Pi panes.")


class PiRequestPopupTests(unittest.TestCase):
    def test_size_fits_display_columns_and_caps_each_axis(self):
        self.assertEqual(_popup_size("作業 e\u0301\nshort", 120, 40), (8, 5))
        self.assertEqual(_popup_size("x" * 200, 101, 40), (85, 4))
        self.assertEqual(_popup_size("\n".join(["abc"] * 100), 120, 41), (5, 30))

    def test_popup_uses_completed_table_current_size_action_title_and_cleans_up(self):
        for action in ("reload", "restart"):
            with self.subTest(action=action):
                client, less = "/dev/pts/17", "/tmp/bin ' $; /less"
                table = "界" * 26 + "\n" + "\n".join(["result $(echo no); ' &"] * 10)
                client_info = iter((f"{client}\t0\t123\t20\t10", f"{client}\t0\t123\t120\t40"))
                tmux, outputs = Mock(spec=Tmux), []
                with (patch("workmux.pi_reload._popup_less", return_value=less),
                      patch("workmux.pi_reload.request_table", return_value=table) as table_function):
                    def run(*args):
                        if args[0] == "display-message":
                            self.assertEqual(args[1:4], ("-p", "-c", client))
                            return next(client_info)
                        self.assertEqual(args[0], "display-popup")
                        table_function.assert_called_once_with(tmux, action)
                        options = {arg: args[args.index(arg) + 1] for arg in ("-c", "-T", "-w", "-h")}
                        self.assertEqual(options, {"-c": client, "-T": f"Pi {action}", "-w": "54", "-h": "14"})
                        env = dict(args[i + 1].split("=", 1) for i, arg in enumerate(args) if arg == "-e")
                        self.assertEqual(env["WORKMUX_PI_LESS"], less)
                        output = Path(env["WORKMUX_PI_OUTPUT"])
                        outputs.append(output)
                        self.assertEqual(output.read_text(encoding="utf-8"), table + "\n")
                        self.assertNotIn("$(echo no)", args[-1])
                        return ""
                    tmux.run.side_effect = run
                    request_popup(tmux, client, action)
                self.assertEqual([call.args[0] for call in tmux.run.call_args_list],
                                 ["display-message", "display-message", "display-popup"])
                self.assertFalse(outputs[0].parent.exists())

    def test_missing_or_unsupported_less_is_rejected_before_either_action(self):
        for action in ("reload", "restart"):
            for executable in (None, "/usr/bin/less"):
                with self.subTest(action=action, executable=executable):
                    tmux = Mock(spec=Tmux)
                    with (patch("workmux.pi_reload.shutil.which", return_value=executable),
                          patch("workmux.pi_reload.subprocess.run", return_value=CompletedProcess([], 0, stdout=b"no mouse option")),
                          patch("workmux.pi_reload.request_table") as table_function):
                        with self.assertRaisesRegex(WorkmuxError, "requires less with --mouse support"):
                            request_popup(tmux, "/dev/pts/17", action)
                    table_function.assert_not_called()
                    tmux.run.assert_not_called()

    def test_invalid_control_and_tiny_clients_are_rejected_before_either_action(self):
        for action in ("reload", "restart"):
            for client_info in ("/dev/pts/18\t0\t123\t120\t40", "/dev/pts/17\t1\t123\t120\t40", "/dev/pts/17\t0\t123\t2\t3"):
                with self.subTest(action=action, client_info=client_info):
                    tmux = Mock(spec=Tmux)
                    tmux.run.return_value = client_info
                    with (patch("workmux.pi_reload._popup_less", return_value="/usr/bin/less"),
                          patch("workmux.pi_reload.request_table") as table_function):
                        with self.assertRaises(WorkmuxError):
                            request_popup(tmux, "/dev/pts/17", action)
                    table_function.assert_not_called()
                    tmux.run.assert_called_once()

    def test_client_replaced_during_action_does_not_receive_popup(self):
        for action in ("reload", "restart"):
            with self.subTest(action=action):
                tmux = Mock(spec=Tmux)
                tmux.run.side_effect = ["/dev/pts/17\t0\t123\t120\t40", "/dev/pts/17\t0\t456\t120\t40"]
                with (patch("workmux.pi_reload._popup_less", return_value="/usr/bin/less"),
                      patch("workmux.pi_reload.request_table", return_value="No running Pi panes.") as table_function):
                    with self.assertRaisesRegex(WorkmuxError, f"client changed during Pi {action}"):
                        request_popup(tmux, "/dev/pts/17", action)
                table_function.assert_called_once_with(tmux, action)
                self.assertEqual([call.args[0] for call in tmux.run.call_args_list], ["display-message", "display-message"])
