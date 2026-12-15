"""Check that direct help explains the contracts needed to use a command safely."""

from contextlib import redirect_stderr, redirect_stdout
import io
import os
import unittest
from unittest.mock import patch

from workmux.cli import main


class CliHelpTests(unittest.TestCase):
    def help_text(self, *command):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, clear=True), patch("sys.argv", ["workmux"]), \
                patch("workmux.cli.Tmux") as tmux, redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as exit_code:
                main([*command, "--help"])
        self.assertEqual(exit_code.exception.code, 0, stderr.getvalue())
        self.assertEqual(stderr.getvalue(), "")
        tmux.assert_not_called()
        return " ".join(stdout.getvalue().split())

    def assert_mentions(self, text, *phrases):
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, text)

    def test_root_help_explains_server_selection(self):
        help_text = self.help_text()
        self.assert_mentions(help_text, "tmux -L", "tmux -S", "before the command", "server named workmux",
                             "same running server", "$3 (session)", "@12 (window)", "%42 (pane)",
                             "pass a pane ID from that server instead of inheriting $TMUX_PANE",
                             "workmux COMMAND --help")

    def test_session_help_shows_required_alternative_targets(self):
        self.assertIn("(--interactive | NAME)", self.help_text("session", "new"))
        self.assertIn("(--index INDEX | TARGET)", self.help_text("session", "select"))

    def test_attach_is_documented_only_as_a_session_new_option(self):
        self.assertNotRegex(self.help_text(), r"[{,]attach[,}]")
        self.assert_mentions(self.help_text("session", "new"), "--attach", "outside tmux only")

    def test_enable_help_distinguishes_server_memory_from_config_files(self):
        help_text = self.help_text("enable")
        self.assert_mentions(help_text, "source pane's session", "server memory",
                             "other sessions retain native behavior", "Does not write or reload tmux configuration files")

    def test_team_guide_separates_timeout_recovery_from_teardown(self):
        guide = self.help_text("team")
        handoff, _, cleanup = guide.partition("Close when done:")
        status = 'workmux --socket "$SOCKET" team status --window "$WINDOW_ID"'
        self.assert_mentions(handoff, "window_id", "valid only on the launching tmux server", "lead_pid",
                             "lead_pane_id", "Ask once for acknowledgment; registration is not delivery",
                             "inspect the window before relaunching", status)
        self.assertLess(handoff.index("workmux team new 'Review parser'"), handoff.index(status))
        self.assertNotIn("team kill", handoff)
        self.assert_mentions(cleanup, 'workmux --socket "$SOCKET" team kill --window "$WINDOW_ID"',
                             "Closes all panes", "removes the window from all linked sessions",
                             "team clear", "does not close or stop anything")
        for preflight in ("team status", "list-panes", "list-windows", "Only if authorized"):
            with self.subTest(preflight=preflight):
                self.assertNotIn(preflight, cleanup)

    def test_team_new_help_explains_prerequisites_and_failed_registration(self):
        help_text = self.help_text("team", "new")
        self.assert_mentions(help_text, "pane in a Workmux session", "pi on PATH", "Workmux Pi extension",
                             "startup", "stdout", '"window_id"', '"lead_pane_id"', '"lead_pid"',
                             "null", "nonzero", "stderr", "window stays open", "team status before retrying",
                             "NAME-teammate1", "NAME-teammate2", "Linux with /proc and pidfd",
                             'forward "$@"', "workmux team new --profile lead 'Review parser'")
        self.assertLess(help_text.index("Output:"), help_text.index("Examples"))
        self.assertNotIn("[team.profiles.", help_text)

    def test_team_status_help_distinguishes_lead_lookup_from_teammate_json(self):
        help_text = self.help_text("team", "status")
        self.assert_mentions(help_text, "Read-only", "--window", "%42", "never the lead PID", '"teammate 1"',
                             '"teammate 2"', "complete live registered teammate PID pair",
                             "null means no such pair is available, not that no workers are running",
                             "exits nonzero, not with JSON null")

    def test_team_reset_help_explains_scope_and_output(self):
        help_text = self.help_text("team", "reset")
        self.assert_mentions(help_text, "original lead pane", "Linux", "pidfd", "[--profile PROFILE]", "phase name",
                             "stop and replace both", "JSON", '"teammate 1"', '"teammate 2"', "no partial pair",
                             "NAME-teammate1", "NAME-teammate2", "plain Pi", "Without --profile",
                             "saved project directory", "workmux team reset 'Review parser'")

    def test_team_kill_help_explains_targeting_and_native_teardown(self):
        help_text = self.help_text("team", "kill")
        self.assert_mentions(help_text, "kill-window", "--window", "$TMUX_PANE", "--server", "--socket",
                             "linked sessions", "No team metadata is required", "Success is silent")

    def test_team_clear_help_distinguishes_clear_from_teardown(self):
        help_text = self.help_text("team", "clear")
        self.assert_mentions(help_text, "--pane", "metadata", "does not close any pane or stop any process",
                             "can no longer be queried or reset")

    def test_bwrap_help_explains_requirements_and_guardrail_limit(self):
        help_text = self.help_text("team", "launch", "bwrap")
        self.assert_mentions(help_text, "Linux", "user namespaces", "no filesystem restrictions by default",
                             "--read-only=.", "--read-write", "does not fall back to plain Pi", "-- PI_ARG")
        self.assertRegex(help_text, r"not (?:a security boundary|security isolation)")

    def test_pi_extension_help_explains_installation_safety_and_status_scope(self):
        self.assert_mentions(self.help_text("pi"), "install", "uninstall", "status", "reload", "restart")
        for action in ("install", "uninstall"):
            self.assert_mentions(self.help_text("pi", action), "Pi", "edited", "unowned", "symlinks",
                                 "/reload", "--agent-dir", "$PI_CODING_AGENT_DIR", "~/.pi/agent")
        self.assert_mentions(self.help_text("pi", "status"), "Read-only", "conflicts", "available updates",
                             "without writing files", "Does not check whether Pi is installed",
                             "running instance has loaded the extension", "--agent-dir")
        self.assertNotRegex(self.help_text(), r"[{,](?:install|uninstall)[,}]")
        self.assertNotIn("hook", self.help_text("agent"))

    def test_agent_list_help_explains_read_only_snapshot_and_failure_contract(self):
        help_text = self.help_text("agent", "list")
        self.assert_mentions(help_text, "--json", "Required", "Read-only", "enabled sessions",
                             "No source pane, sidebar, or attached client", "never starts a server",
                             "pending native tmux alert", "not a persistent inbox", "finished does not mean success",
                             "UTF-8", "LF", "version 1", "4 MiB", "empty array", "Missing server",
                             "timeout", "nonzero", "stderr", "no snapshot", "has_native_alerts boolean",
                             "Unclassified native window alerts", "never as agents")
        self.assertNotIn("--pane", help_text)
        self.assertIn("watch", self.help_text("agent"))

    def test_agent_watch_help_explains_streaming_and_lifecycle(self):
        help_text = self.help_text("agent", "watch")
        self.assert_mentions(help_text, "--json", "Required", "Read-only", "enabled sessions",
                             "No source pane, sidebar, or attached client", "never starts a server",
                             "UTF-8", "LF", "version 1", "4 MiB", "empty array", "Missing server",
                             "timeout", "nonzero", "stderr", "failed sample", "immediately",
                             "once a second", "only changes", "including empty", "heartbeat every 10 seconds",
                             "flushed immediately", "three seconds", "closed pipe ends quietly",
                             "No reconnect or event replay", "Ctrl-C", "SIGTERM", "has_native_alerts boolean",
                             "native alert flag remains independent")
        self.assertNotIn("--pane", help_text)
        self.assertNotIn("--interval", help_text)

    def test_pi_reload_leaf_explains_server_wide_scope_and_acknowledgment(self):
        help_text = self.help_text("pi", "reload")
        self.assert_mentions(help_text, "/reload", "selected tmux server", "non-Workmux sessions", "draft",
                             "prompt", "Applied", "No response", "Exit 0 does not mean all panes reloaded",
                             "--popup", "less", "changes output only")
        self.assertNotIn("--pane", help_text)

    def test_pi_restart_leaf_explains_scope_receipt_and_activity_risks(self):
        help_text = self.help_text("pi", "restart")
        self.assert_mentions(help_text, "selected tmux server", "non-Workmux sessions", "saved conversation",
                             "inherited PATH", "fresh persistent session", "new empty identity", "current settings",
                             "--no-session", "missing or unreadable saved files", "unsafe unsaved state", "session selectors",
                             "unsafe branches", "unsupported launches",
                             "No rollback", "directly launched pane", "WARNING", "!/!!", "/settings",
                             "Inspect ALL target Pi panes", "observable busy", "drafts", "extension prompts",
                             "Applied", "replacement Pi confirmed", "not TUI or peer-message readiness",
                             "unconfirmed, not necessarily failed", "Exit 0 does not mean all panes restarted",
                             "no automatic retry or fallback", "workmux pi install", "manual /reload", "--popup")
        self.assertNotIn("--pane", help_text)
        self.assertNotIn("--force", help_text)


if __name__ == "__main__":
    unittest.main()
