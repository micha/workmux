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

    def test_workspace_help_shows_required_alternative_targets(self):
        self.assertIn("(--interactive | NAME)", self.help_text("workspace", "new"))
        self.assertIn("(--index INDEX | TARGET)", self.help_text("workspace", "select"))

    def test_enable_help_distinguishes_server_memory_from_config_files(self):
        help_text = self.help_text("enable")
        self.assert_mentions(help_text, "source pane's session", "server memory",
                             "other sessions retain native behavior", "Does not write or reload tmux configuration files")

    def test_team_guide_separates_timeout_recovery_from_teardown(self):
        guide = self.help_text("team")
        handoff, _, cleanup = guide.partition("Manual cleanup")
        status = 'workmux --socket "$SOCKET" team status --window "$WINDOW_ID"'
        self.assert_mentions(handoff, "window_id", "lead_pid", "acknowledgment", "times out", "duplicate", status)
        self.assertNotIn("kill-window", handoff)
        self.assert_mentions(cleanup, "lead_pane_id", 'tmux -S "$SOCKET" list-panes -t "$WINDOW_ID"',
                             'tmux -S "$SOCKET" kill-window -t "$WINDOW_ID"', "linked sessions", "authorized")

    def test_team_new_help_explains_prerequisites_and_failed_registration(self):
        help_text = self.help_text("team", "new")
        self.assert_mentions(help_text, "pane in a Workmux workspace", "pi on PATH", "Workmux Pi extension",
                             "startup", "stdout", '"window_id"', '"lead_pane_id"', '"lead_pid"',
                             "null", "nonzero", "stderr", "tab stays open",
                             "NAME-teammate1", "NAME-teammate2")

    def test_team_status_help_distinguishes_lead_lookup_from_teammate_json(self):
        help_text = self.help_text("team", "status")
        self.assert_mentions(help_text, "Read-only", "--window", "%42", "no lead PID", '"teammate 1"',
                             '"teammate 2"', "nonzero, not JSON null", "complete live registered teammate pair")

    def test_team_reset_help_explains_scope_and_output(self):
        help_text = self.help_text("team", "reset")
        self.assert_mentions(help_text, "original lead pane", "Linux", "pidfd", "--profile", "phase name",
                             "stop and replace both", "JSON", '"teammate 1"', '"teammate 2"', "no partial pair",
                             "NAME-teammate1", "NAME-teammate2")

    def test_team_clear_help_distinguishes_clear_from_teardown(self):
        help_text = self.help_text("team", "clear")
        self.assert_mentions(help_text, "--pane", "metadata", "does not close any pane or stop any process",
                             "can no longer be queried or reset")

    def test_bwrap_help_explains_requirements_and_guardrail_limit(self):
        help_text = self.help_text("team", "launch", "bwrap")
        self.assert_mentions(help_text, "Linux", "Bubblewrap 0.11", "user namespaces", "read-only",
                             "--read-write", "no unrestricted fallback", "-- PI_ARG")
        self.assertRegex(help_text, r"not (?:a security boundary|security isolation)")

    def test_pi_reload_leaf_explains_server_wide_scope_and_acknowledgment(self):
        help_text = self.help_text("pi", "reload")
        self.assert_mentions(help_text, "/reload", "selected tmux server", "non-Workmux sessions", "draft",
                             "prompt", "Applied", "No response", "Exit 0 does not mean all panes reloaded",
                             "--popup", "less", "changes output only")
        self.assertNotIn("--pane", help_text)


if __name__ == "__main__":
    unittest.main()
