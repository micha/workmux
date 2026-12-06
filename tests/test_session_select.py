"""Session selection by exact target or sidebar position."""

import io
import json
import os
import unittest
from unittest.mock import patch

from workmux.cli import main, parser, resolve_session
from workmux.core import Tmux, WorkmuxError, Session


class SessionSelectTests(unittest.TestCase):
    snapshot = ('$2\tzebra\t/tmp/z\t1\t\n'
                '$9\talpha\t/tmp/a\t1\t\n'
                '$1\t3\t/tmp/n\t1\t\n'
                '$0\tunmanaged\t/tmp/u\t0\t')

    def test_checkout_depth_parsed_from_session_snapshot(self):
        for value, expected in (('', None), ('broken', None), ('-1', None), ('0', 0), ('3', 3)):
            with self.subTest(value=value), patch.object(
                Tmux, 'run', return_value=f'$1\tone\t/tmp\t1\t{value}'
            ):
                self.assertEqual(Tmux().sessions()[0].checkout_max_depth, expected)

    def test_indexes_use_sidebar_session_order_not_session_ids(self):
        tmux = Tmux()
        with patch.object(tmux, 'run', return_value=self.snapshot):
            for index, expected in enumerate(('$1', '$9', '$2'), 1):
                with self.subTest(index=index):
                    self.assertEqual(resolve_session(tmux, None, index=index), expected)
            for target in ('3', '$1'):
                self.assertEqual(resolve_session(tmux, target), '$1')

    def test_invalid_indexes_and_empty_list(self):
        tmux = Tmux()
        with patch.object(tmux, 'run', return_value=self.snapshot):
            for index in (0, -1, 4):
                with self.subTest(index=index), self.assertRaisesRegex(WorkmuxError, 'index out of range'):
                    resolve_session(tmux, None, index=index)
        with patch.object(tmux, 'run', return_value=''):
            with self.assertRaisesRegex(WorkmuxError, 'No sessions'):
                resolve_session(tmux, None, index=1)

    def test_parser_requires_exactly_one_selection_mode(self):
        for arguments in ([], ['alpha', '--index', '1'], ['--index', 'abc']):
            with self.subTest(arguments=arguments), patch('sys.stderr', new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as error:
                    parser().parse_args(['session', 'select', *arguments])
                self.assertEqual(error.exception.code, 2)

    def test_cli_resolves_index_and_preserves_client_and_pane_options(self):
        with patch.dict(os.environ, {'TMUX_PANE': '%5'}, clear=True), \
                patch('workmux.cli.Tmux') as tmux:
            tmux.return_value.sessions.return_value = [
                Session('$9', 'alpha', '/tmp/a'),
                Session('$2', 'zebra', '/tmp/z'),
            ]
            self.assertEqual(main(['session', 'select', '--index', '2',
                                   '--client', '/dev/pts/7', '--pane', '%8']), 0)
            tmux.return_value.select_session.assert_called_once_with('$2', '%8', '/dev/pts/7')

    def test_cli_list_uses_session_names_and_exact_output_fields(self):
        session = Session('$9', 'Project name', '/tmp/a', 3)
        with patch.dict(os.environ, {}, clear=True), patch('workmux.cli.Tmux') as tmux:
            tmux.return_value.sessions.return_value = [session]
            with patch('sys.stdout', new_callable=io.StringIO) as stdout:
                self.assertEqual(main(['session', 'list']), 0)
                self.assertEqual(stdout.getvalue(), '$9\tProject name\t/tmp/a\n')
            with patch('sys.stdout', new_callable=io.StringIO) as stdout:
                self.assertEqual(main(['session', 'list', '--json']), 0)
                self.assertEqual(json.loads(stdout.getvalue()), [{
                    'id': '$9', 'name': 'Project name', 'directory': '/tmp/a', 'checkout_max_depth': 3,
                }])

    def test_cli_invalid_index_does_not_switch(self):
        with patch.dict(os.environ, {'TMUX_PANE': '%5'}, clear=True), \
                patch('workmux.cli.Tmux') as tmux, \
                patch('sys.stderr', new_callable=io.StringIO) as stderr:
            tmux.return_value.sessions.return_value = [object()]
            self.assertEqual(main(['session', 'select', '--index', '0']), 1)
            self.assertIn('index out of range', stderr.getvalue())
            tmux.return_value.select_session.assert_not_called()
