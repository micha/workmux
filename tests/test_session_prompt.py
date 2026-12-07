import io
from importlib.util import find_spec
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from workmux.cli import main, parser
from workmux.core import Tmux, WorkmuxError, Session, validate_directory
from workmux.session_prompt import directory_matches, prompt_session


class SessionPromptTests(unittest.TestCase):
    def test_completion_only_lists_directories_and_preserves_literal_paths(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, HOME=temporary):
            directory = Path(temporary)
            (directory / 'Git Projects' / 'a $literal; directory').mkdir(parents=True)
            (directory / 'Git file').touch()
            (directory / '.hidden').mkdir()
            self.assertEqual(directory_matches('~'), ['~/'])
            self.assertEqual(directory_matches('~/'), ['~/Git Projects/'])
            self.assertEqual(directory_matches('~/Git'), ['~/Git Projects/'])
            self.assertEqual(directory_matches('~/.h'), ['~/.hidden/'])
            self.assertEqual(directory_matches('~/Git Projects/a'), ['~/Git Projects/a $literal; directory/'])
            self.assertEqual(directory_matches('~/missing/'), [])

    @unittest.skipUnless(find_spec('readline'), 'Python readline is required')
    def test_prompt_uses_resolved_parent_and_basename_without_asking_for_name(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, HOME=temporary), \
                patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True), \
                patch('builtins.input', side_effect=['']) as read:
            path = Path(temporary) / 'owner' / 'Project With Spaces'
            name_taken = Mock(return_value=False)
            self.assertEqual(prompt_session('~/owner/other/../Project With Spaces', name_taken),
                             ('owner/Project With Spaces', str(path)))
            name_taken.assert_called_once_with('owner/Project With Spaces')
            read.assert_called_once_with('Directory: ')
            self.assertFalse(path.parent.exists())

    @unittest.skipUnless(find_spec('readline'), 'Python readline is required')
    def test_prompt_asks_for_name_when_default_is_taken_or_invalid(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True):
            for basename, entered, expected in (('project', '', 'owner/project'), ('project', 'other', 'other'),
                                                ('project.v2', 'custom', 'custom')):
                with self.subTest(basename=basename, entered=entered), \
                        patch('builtins.input', side_effect=['', entered]) as read:
                    path = Path(temporary) / 'owner' / basename
                    name_taken = Mock(return_value=True)
                    self.assertEqual(prompt_session(str(path), name_taken), (expected, str(path)))
                    self.assertEqual(read.call_count, 2)
                    if basename == 'project':
                        self.assertEqual(read.call_args.args, ('Name: ',))
                        name_taken.assert_called_once_with('owner/project')
                    else:
                        self.assertIn('not a valid session name', read.call_args.args[0])
                        name_taken.assert_not_called()

    @unittest.skipUnless(find_spec('readline'), 'Python readline is required')
    def test_top_level_directory_uses_basename_and_root_requires_manual_name(self):
        for directory, inputs, expected in (('/project', [''], 'project'), ('/', ['', 'custom'], 'custom')):
            with self.subTest(directory=directory), \
                    patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True), \
                    patch('workmux.session_prompt.Path.resolve', return_value=Path(directory)), \
                    patch('builtins.input', side_effect=inputs) as read:
                name_taken = Mock(return_value=False)
                self.assertEqual(prompt_session(directory, name_taken), (expected, directory))
                if directory == '/':
                    self.assertIn('not a valid session name', read.call_args.args[0])
                    name_taken.assert_not_called()
                else:
                    read.assert_called_once_with('Directory: ')
                    name_taken.assert_called_once_with('project')

    @unittest.skipUnless(find_spec('readline'), 'Python readline is required')
    def test_default_name_uses_symlink_target_and_validates_both_components(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True):
            target = Path(temporary) / 'owner' / 'project'
            target.mkdir(parents=True)
            link = Path(temporary) / 'different-name'
            link.symlink_to(target, target_is_directory=True)
            with patch('builtins.input', side_effect=['']) as read:
                name_taken = Mock(return_value=False)
                self.assertEqual(prompt_session(str(link), name_taken), ('owner/project', str(target)))
                name_taken.assert_called_once_with('owner/project')
                read.assert_called_once_with('Directory: ')
            for parent, basename in (('invalid.owner', 'project'), ('p' * 40, 'r' * 40)):
                with self.subTest(parent=parent), patch('builtins.input', side_effect=['', 'custom']) as read:
                    path = Path(temporary) / parent / basename
                    name_taken = Mock(return_value=False)
                    self.assertEqual(prompt_session(str(path), name_taken), ('custom', str(path)))
                    self.assertIn('not a valid session name', read.call_args.args[0])
                    name_taken.assert_not_called()
                    self.assertFalse(path.exists())

    @unittest.skipUnless(find_spec('readline'), 'Python readline is required')
    def test_prompt_cancellation_never_creates_directories_or_sessions(self):
        with tempfile.TemporaryDirectory() as temporary, patch('workmux.cli.Tmux') as tmux, \
                patch('sys.stdin.isatty', return_value=True), patch('sys.stdout.isatty', return_value=True):
            path = Path(temporary) / 'not-created'
            tmux.return_value.session_name_taken.return_value = True
            for steps in ([EOFError], [str(path), KeyboardInterrupt]):
                with self.subTest(steps=steps), patch('builtins.input', side_effect=steps):
                    self.assertEqual(main(['session', 'new', '--interactive']), 0)
                    self.assertFalse(path.exists())
                    tmux.return_value.new_session.assert_not_called()

    def test_interactive_mode_requires_a_terminal(self):
        with patch('sys.stdin', new_callable=io.StringIO), patch('workmux.cli.Tmux') as tmux, \
                patch('sys.stderr', new_callable=io.StringIO) as stderr:
            self.assertEqual(main(['session', 'new', '--interactive']), 1)
            self.assertIn('requires a terminal', stderr.getvalue())
            tmux.return_value.new_session.assert_not_called()

    def test_interactive_mode_opts_in_to_directory_creation(self):
        with patch.dict(os.environ, {}, clear=True), \
                patch('workmux.session_prompt.prompt_session', return_value=('label', '/dir')), \
                patch('workmux.cli.Tmux') as tmux, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(main(['session', 'new', '--interactive']), 0)
            tmux.return_value.new_session.assert_called_once_with(
                'label', '/dir', create_directory=True, reuse_existing=True,
            )
            tmux.return_value.new_session.reset_mock()
            self.assertEqual(main(['session', 'new', 'other', '--dir', '/other']), 0)
            tmux.return_value.new_session.assert_called_once_with(
                'other', '/other', create_directory=False, reuse_existing=False,
            )
            tmux.return_value.run.assert_not_called()

    def test_interactive_finds_moved_panes_session_by_tty(self):
        with patch.dict(os.environ, {'TMUX': '/tmp/socket,123,1'}, clear=True), \
                patch('os.ttyname', return_value='/dev/pts/2'), \
                patch('workmux.session_prompt.prompt_session', return_value=('label', '/dir')), \
                patch('workmux.cli.Tmux') as tmux, patch('sys.stdout', new_callable=io.StringIO):
            server = tmux.return_value
            server.run.side_effect = ['/dev/pts/1\t$1\n/dev/pts/2\t$3', '/dev/pts/4', '']
            server.new_session.return_value = '$5'
            self.assertEqual(main(['session', 'new', '--interactive']), 0)
            self.assertEqual(server.method_calls, [
                call.run('list-panes', '-a', '-F', '#{pane_tty}\t#{session_id}'),
                call.run('list-clients', '-t', '$3', '-F', '#{client_name}'),
                call.new_session('label', '/dir', create_directory=True, reuse_existing=True),
                call.run('switch-client', '-c', '/dev/pts/4', '-t', '$5'),
            ])

    def test_interactive_does_not_guess_when_source_client_is_ambiguous(self):
        with patch.dict(os.environ, {'TMUX': '/tmp/socket,123,1'}, clear=True), \
                patch('os.ttyname', return_value='/dev/pts/2'), \
                patch('workmux.session_prompt.prompt_session', return_value=('label', '/dir')), \
                patch('workmux.cli.Tmux') as tmux, patch('sys.stderr', new_callable=io.StringIO) as stderr:
            tmux.return_value.run.side_effect = ['/dev/pts/3\t$1', '/dev/pts/1\n/dev/pts/4']
            self.assertEqual(main(['session', 'new', '--interactive']), 1)
            self.assertIn('requires exactly one attached client', stderr.getvalue())
            tmux.return_value.run.assert_called_with('list-clients', '-t', '$1', '-F', '#{client_name}')
            tmux.return_value.new_session.assert_not_called()

    def test_creation_does_not_switch_for_another_server_or_noninteractive_mode(self):
        with patch.dict(os.environ, {'TMUX': '/tmp/socket,123,1'}, clear=True), \
                patch('workmux.session_prompt.prompt_session', return_value=('label', '/dir')), \
                patch('workmux.cli.Tmux') as tmux, patch('sys.stdout', new_callable=io.StringIO):
            self.assertEqual(main(['--socket', '/tmp/other', 'session', 'new', '--interactive']), 0)
            self.assertEqual(main(['session', 'new', 'named']), 0)
            tmux.return_value.run.assert_not_called()

    def test_native_or_renamed_tmux_sessions_can_take_the_default_name(self):
        tmux = Tmux()
        with patch.object(tmux, 'sessions', return_value=[Session('$1', 'renamed', '/dir')]), \
                patch.object(tmux, 'run', return_value='renamed\nnative'):
            for name in ('renamed', 'native'):
                with self.subTest(name=name):
                    self.assertTrue(tmux.session_name_taken(name))
            self.assertFalse(tmux.session_name_taken('original'))
            self.assertFalse(tmux.session_name_taken('free'))

    def test_name_collision_in_another_directory_does_not_reuse_or_create(self):
        tmux = Tmux()
        with tempfile.TemporaryDirectory() as temporary, patch.object(tmux, 'run') as run, \
                patch.object(tmux, 'sessions', return_value=[Session('$1', 'label', temporary)]):
            missing = Path(temporary) / 'not-created'
            with self.assertRaisesRegex(WorkmuxError, 'different directory'):
                tmux.new_session('label', str(missing), create_directory=True, reuse_existing=True)
            self.assertFalse(missing.exists())
            with self.assertRaisesRegex(WorkmuxError, 'Session already exists'):
                tmux.new_session('label', temporary)
            run.assert_not_called()

    def test_two_component_name_reuses_only_its_matching_existing_session(self):
        tmux = Tmux()
        with tempfile.TemporaryDirectory() as temporary, patch.object(tmux, 'run') as run, \
                patch.object(tmux, 'sessions', return_value=[Session('$1', 'owner/project', temporary)]):
            self.assertEqual(tmux.new_session('owner/project', temporary, reuse_existing=True), '$1')
            with self.assertRaisesRegex(WorkmuxError, 'different directory'):
                tmux.new_session('owner/project', str(Path(temporary) / 'other'), reuse_existing=True)
            run.assert_not_called()

    def test_directory_creation_remains_opt_in_and_checks_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / 'a b' / '$literal; child'
            with self.assertRaises(WorkmuxError):
                validate_directory(str(missing))
            self.assertFalse(missing.parent.exists())
            self.assertEqual(validate_directory(str(missing), create=True), str(missing))
            self.assertTrue(missing.is_dir())
            bad = missing / 'bad\tname'
            with self.assertRaises(WorkmuxError):
                validate_directory(str(bad), create=True)
            self.assertFalse(bad.exists())

    def test_parser_requires_a_name_or_interactive_mode_but_not_both(self):
        for arguments in ([], ['label', '--interactive']):
            with self.subTest(arguments=arguments), patch('sys.stderr', new_callable=io.StringIO):
                with self.assertRaises(SystemExit) as error:
                    parser().parse_args(['session', 'new', *arguments])
                self.assertEqual(error.exception.code, 2)
