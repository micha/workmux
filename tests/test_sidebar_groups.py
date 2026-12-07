"""Session grouping preserves tmux ordering, stable targets, and child structure."""

import unittest

from workmux.core import Session, Window
from workmux.git_status import GitStatus
from workmux.sidebar import sidebar_rows


class SessionGroupRowsTests(unittest.TestCase):
    def test_group_headers_session_branches_and_agent_continuations(self):
        sessions = [Session('$1', 'adzerk/ds-1141', '/jobs/adzerk'),
                    Session('$2', 'micha/dml', '/jobs/dml'),
                    Session('$3', 'micha/workmux', '/jobs/workmux')]
        agents = tuple(Window('$2', '@1', 1, 'dml', 'attention', f'%{index}',
                              title='π - dml', pane_index=index) for index in (1, 2))
        windows = [Window('$2', '@1', 1, 'dml', 'attention', agents=agents)]
        status = GitStatus(('clean',), 'master')
        rows = sidebar_rows(sessions, windows, {'$2': status, '$3': status})
        self.assertEqual([row.text for row in rows], [
            'adzerk', '└ 1:ds-1141', '', 'micha', '├ 2:dml',
            '│ ├ ✦ 1.1:π - dml', '│ └ ✦ 1.2:π - dml', '└ 3:workmux',
        ])
        self.assertEqual([row.prefix for row in rows], ['', '└ ', '', '', '├ ', '│ ├ ', '│ └ ', '└ '])
        self.assertEqual([row.key for row in rows], [
            ('group:$1', None), ('$1', None), ('spacer:$2', None), ('group:$2', None), ('$2', None),
            ('$2', '%1'), ('$2', '%2'), ('$3', None),
        ])
        self.assertEqual([row.header for row in rows], [True, False, False, True, False, False, False, False])
        self.assertEqual([row.spacer for row in rows], [False, False, True, False, False, False, False, False])
        self.assertEqual([row.selectable for row in rows], [False, True, False, False, True, True, True, True])
        self.assertIs(rows[4].git_status, status)
        self.assertIs(rows[-1].git_status, status)
        self.assertIsNone(rows[2].git_status)
        self.assertIsNone(rows[3].git_status)
        self.assertEqual(sessions[1].name, 'micha/dml')

    def test_checkout_and_agent_siblings_use_group_continuations(self):
        sessions = [Session('$1', 'team/first', '/job'), Session('$2', 'team/last', '/other')]
        windows = [Window('$1', '@1', 1, 'work', 'working'),
                   Window('$2', '@2', 2, 'logs', 'alert')]
        rows = sidebar_rows(sessions, windows, checkouts={'$1': ('/job/api', '/job/ui'),
                                                        '$2': ('/other/api',)})
        self.assertEqual([row.text for row in rows], [
            'team', '├ 1:first', '│ ├ ⎇ api', '│ ├ ⎇ ui', '│ └ ✦ 1:work',
            '└ 2:last', '  ├ ⎇ api', '  └ 2:logs',
        ])
        self.assertEqual(rows[2].key, ('$1', 'checkout:/job/api'))
        self.assertEqual(rows[6].key, ('$2', 'checkout:/other/api'))

    def test_only_first_slash_splits_and_invalid_splits_stay_flat(self):
        names = ['plain', '/leading', 'trailing/', '/', '', 'group/rest/child',
                 'group//tail', 'other/child']
        sessions = [Session(f'${index}', name, '/jobs') for index, name in enumerate(names)]
        rows = sidebar_rows(sessions, [])
        self.assertEqual([row.text for row in rows], [
            '1:plain', '2:/leading', '3:trailing/', '4:/', '5:', '',
            'group', '├ 6:rest/child', '└ 7:/tail', '', 'other', '└ 8:child',
        ])
        self.assertEqual([row.session for row in rows if row.selectable],
                         [session.id for session in sessions])

    def test_interleaved_groups_repeat_headers_without_reordering_or_continuing(self):
        sessions = [Session('$8', 'z/one', '/jobs'), Session('$3', 'a/two', '/jobs'),
                    Session('$9', 'z/three', '/jobs'), Session('$2', 'flat', '/jobs'),
                    Session('$1', 'z/four', '/jobs')]
        windows = [Window(session.id, f'@{index}', index, 'agent', 'working')
                   for index, session in enumerate(sessions)]
        rows = sidebar_rows(sessions, windows)
        self.assertEqual([row.text for row in rows if row.window is None], [
            'z', '└ 1:one', '', 'a', '└ 2:two', '', 'z', '└ 3:three', '', '4:flat', '', 'z', '└ 5:four',
        ])
        self.assertEqual([row.prefix for row in rows if row.window is not None],
                         ['  └ ', '  └ ', '  └ ', '└ ', '  └ '])
        self.assertEqual([row.session for row in rows if row.selectable and row.window is None],
                         [session.id for session in sessions])
        self.assertEqual(len({row.key for row in rows}), len(rows))
        self.assertTrue(all(not row.key[0].startswith('$') for row in rows if not row.selectable))

    def test_prefix_metadata_excludes_literal_guides_and_labels_are_sanitized(self):
        sessions = [Session('$1', '│team/├literal\x1b', '/jobs'),
                    Session('$2', '│team/└other', '/jobs')]
        rows = sidebar_rows(sessions, [Window('$1', '@2', 2, '│title\n', 'working')])
        self.assertEqual([(row.text, row.prefix) for row in rows], [
            ('│team', ''), ('├ 1:├literal ', '├ '), ('│ └ ✦ 2:│title ', '│ └ '),
            ('└ 2:└other', '└ '),
        ])

    def test_group_rename_or_reposition_does_not_change_session_or_child_keys(self):
        session = Session('$7', 'team/repo', '/jobs')
        window = Window('$7', '@3', 3, 'agent', 'working', '%9')
        before = sidebar_rows([session], [window], checkouts={'$7': ('/jobs/api',)})
        after = sidebar_rows([Session('$1', 'elsewhere', '/jobs'),
                              Session('$7', 'new/team/repo', '/jobs')], [window],
                             checkouts={'$7': ('/jobs/api',)})
        self.assertEqual([row.key for row in before if row.selectable],
                         [row.key for row in after if row.selectable and row.session == '$7'])
        self.assertEqual(before[0].key, after[2].key)
