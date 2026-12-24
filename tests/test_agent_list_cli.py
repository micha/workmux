"""Machine-only agent list CLI."""

import io
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from workmux.activity import encode_snapshot
from workmux.cli import main
from workmux.core import WorkmuxError


class AgentListCliTests(unittest.TestCase):
    def test_json_is_required_and_no_source_pane_is_accepted(self):
        for arguments in (("agent", "list"), ("agent", "list", "--json", "--pane", "%1")):
            with self.subTest(arguments=arguments), patch("workmux.cli.Tmux") as tmux, \
                    patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as error:
                    main(list(arguments))
                self.assertEqual(error.exception.code, 2)
                tmux.assert_not_called()

    def test_server_selectors_follow_existing_rules_without_source_pane(self):
        cases = (({}, [], "workmux", None),
                 ({"TMUX": "/tmp/current socket,123,0"}, [], "workmux", "/tmp/current socket"),
                 ({"TMUX": "/tmp/current,123,0"}, ["--server", "chosen"], "chosen", None),
                 ({"TMUX": "/tmp/current,123,0"}, ["--socket", "/tmp/other '$;"],
                  "workmux", "/tmp/other '$;"))
        for environment, selector, server, socket in cases:
            output = io.BytesIO()
            with self.subTest(selector=selector, environment=environment), \
                    patch.dict(os.environ, environment, clear=True), patch("workmux.cli.Tmux") as tmux, \
                    patch("workmux.activity.agent_snapshot", return_value={"version": 2, "server_id": "test", "agents": [], "alerts": []}) as sample, \
                    patch("sys.stdout", SimpleNamespace(buffer=output)):
                self.assertEqual(main([*selector, "agent", "list", "--json"]), 0)
            tmux.assert_called_once_with(server=server, socket=socket, start_server=False)
            sample.assert_called_once_with(tmux.return_value)
            tmux.return_value.report_agent_state.assert_not_called()
            self.assertEqual(output.getvalue(), b'{"version":2,"server_id":"test","agents":[],"alerts":[]}\n')

    def test_snapshot_and_encoding_errors_emit_no_output(self):
        for failure in ("sample", "encoding"):
            output, errors = io.BytesIO(), io.StringIO()
            with self.subTest(failure=failure), patch.dict(os.environ, {}, clear=True), \
                    patch("workmux.cli.Tmux"), \
                    patch("workmux.activity.agent_snapshot", return_value={"version": 2, "server_id": "test", "agents": [], "alerts": []}) as sample, \
                    patch("workmux.activity.encode_snapshot", wraps=encode_snapshot) as encode, \
                    patch("sys.stdout", SimpleNamespace(buffer=output)), patch("sys.stderr", errors):
                operation = sample if failure == "sample" else encode
                operation.side_effect = WorkmuxError("bounded query failed")
                self.assertEqual(main(["agent", "list", "--json"]), 1)
            self.assertEqual(output.getvalue(), b"")
            self.assertEqual(errors.getvalue(), "workmux: bounded query failed\n")


if __name__ == "__main__":
    unittest.main()
