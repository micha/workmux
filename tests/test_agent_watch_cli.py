"""Machine-only watch dispatch, scoped signals, and diagnostics."""

import io
import os
import signal
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from workmux.cli import main
from workmux.core import WorkmuxError


class AgentWatchCliTests(unittest.TestCase):
    def test_json_is_required_and_no_watch_options_or_source_pane_are_accepted(self):
        for arguments in (("agent", "watch"), ("agent", "watch", "--json", "--pane", "%1"),
                          ("agent", "watch", "--json", "--interval", "1"),
                          ("agent", "watch", "--json", "--heartbeat", "10")):
            with self.subTest(arguments=arguments), patch("workmux.cli.Tmux") as tmux, \
                    patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as error:
                    main(list(arguments))
                self.assertEqual(error.exception.code, 2)
                tmux.assert_not_called()

    def test_server_selectors_match_list_and_writer_uses_stdout_fd(self):
        cases = (({}, [], "workmux", None),
                 ({"TMUX": "/tmp/current socket,123,0"}, [], "workmux", "/tmp/current socket"),
                 ({"TMUX": "/tmp/current,123,0"}, ["--server", "chosen"], "chosen", None),
                 ({"TMUX": "/tmp/current,123,0"}, ["--socket", "/tmp/other '$;"],
                  "workmux", "/tmp/other '$;"))
        for environment, selector, server, socket in cases:
            with self.subTest(selector=selector, environment=environment), \
                    patch.dict(os.environ, environment, clear=True), patch("workmux.cli.Tmux") as tmux, \
                    patch("workmux.activity_watch.ActivityWriter") as writer, \
                    patch("workmux.activity_watch.watch_agent") as watch, \
                    patch("sys.stdout", SimpleNamespace(fileno=lambda: 17)):
                previous = signal.getsignal(signal.SIGTERM)
                self.assertEqual(main([*selector, "agent", "watch", "--json"]), 0)
                self.assertIs(signal.getsignal(signal.SIGTERM), previous)
            tmux.assert_called_once_with(server=server, socket=socket, start_server=False)
            writer.assert_called_once_with(17)
            watch.assert_called_once_with(tmux.return_value, writer.return_value.__enter__.return_value)
            writer.return_value.__exit__.assert_called_once()
            tmux.return_value.report_agent_state.assert_not_called()

    def test_closed_pipe_and_signals_are_quiet_and_release_writer(self):
        def terminated(*_args):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        for failure, expected in ((BrokenPipeError(), 0), (KeyboardInterrupt(), 130), (terminated, 143)):
            errors = io.StringIO()
            with self.subTest(expected=expected), patch("workmux.cli.Tmux"), \
                    patch("workmux.activity_watch.ActivityWriter") as writer, \
                    patch("workmux.activity_watch.watch_agent", side_effect=failure), \
                    patch("sys.stdout", SimpleNamespace(fileno=lambda: 17)), patch("sys.stderr", errors):
                previous = signal.getsignal(signal.SIGTERM)
                self.assertEqual(main(["agent", "watch", "--json"]), expected)
                self.assertIs(signal.getsignal(signal.SIGTERM), previous)
            writer.return_value.__exit__.assert_called_once()
            self.assertEqual(errors.getvalue(), "")

    def test_sampling_encoding_and_output_errors_are_diagnostics_not_empty_frames(self):
        for failure in (WorkmuxError("tmux read timed out."), WorkmuxError("Agent activity frame exceeds the 4 MiB limit."),
                        WorkmuxError("Agent activity output timed out."), OSError("write failed")):
            errors = io.StringIO()
            with self.subTest(error=str(failure)), patch("workmux.cli.Tmux"), \
                    patch("workmux.activity_watch.ActivityWriter") as writer, \
                    patch("workmux.activity_watch.watch_agent", side_effect=failure), \
                    patch("sys.stdout", SimpleNamespace(fileno=lambda: 17)), patch("sys.stderr", errors):
                self.assertEqual(main(["agent", "watch", "--json"]), 1)
            writer.return_value.__exit__.assert_called_once()
            self.assertEqual(errors.getvalue(), f"workmux: {failure}\n")


if __name__ == "__main__":
    unittest.main()
