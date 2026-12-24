"""Real blocking Pi dialog on a private server. Offline, without a provider call."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from workmux.core import Tmux
from workmux.plugins import install_pi


# A virtual model that cannot route to a provider. Open a real question before
# dispatch, then hold the run open to observe the post-answer state. Record only
# event names, never terminal output or notification text.
PROBE = r"""
import {appendFileSync, existsSync} from 'node:fs';
export default function (pi) {
  const mark = name => appendFileSync('events', name + '\n');
  pi.events.on('workmux:diagnostic', ({component, result}) => {
    if (component === 'notification') mark(result);
  });
  pi.registerVirtualModel({provider: 'offline-test', id: 'question', name: 'Question',
    route() { throw new Error('No physical model'); }});
  pi.on('session_start', () => mark('ready'));
  pi.on('turn_start', async (_, ctx) => {
    const answer = await ctx.ui.select('Which fixture?', ['First', 'Second']);
    mark(answer === 'First' ? 'answered' : 'cancelled');
    const limit = Date.now() + 30_000;
    while (!existsSync('release') && Date.now() < limit)
      await new Promise(resolve => setTimeout(resolve, 30));
    ctx.abort();
  });
}
"""


def eventually(read, description, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = read()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError(f'Timed out waiting for {description}')


@unittest.skipUnless(sys.platform in ('linux', 'darwin') and shutil.which('pi') and shutil.which('tmux'),
                     'Pi, tmux and publisher process identity required')
class QuestionnaireTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='workmux-question-')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        agent = self.root / 'agent'
        env = dict(PATH=os.environ['PATH'], HOME=directory.name, LANG='C.UTF-8', TERM='tmux-256color',
                   SHELL=shutil.which('bash'), ENV=os.devnull, BASH_ENV=os.devnull,
                   PI_CODING_AGENT_DIR=str(agent), XDG_CONFIG_HOME=directory.name, XDG_RUNTIME_DIR=directory.name)
        isolated = patch.dict(os.environ, env, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        install_pi(str(agent))
        (agent / 'settings.json').write_text('{"defaultProjectTrust":"always","quietStartup":true}')
        (agent / 'extensions' / 'question.ts').write_text(PROBE)
        self.socket = str(self.root / 'test socket')
        self.tmux = Tmux(socket=self.socket)
        self.t = self.tmux.run
        self.addCleanup(self.t, 'kill-server', missing_ok=True)

    def events(self):
        path = self.root / 'events'
        return path.read_text().splitlines() if path.exists() else []

    def snapshot(self):
        data = subprocess.check_output(['workmux', '--socket', self.socket, 'agent', 'list', '--json'],
                                       cwd=self.root, timeout=5)
        return json.loads(data)

    def test_question_survives_selection_and_alert_clearing(self):
        t = self.t
        session, window, pane = t('new-session', '-ds', 'test', '-P', '-F', '#{session_id} #{window_id} #{pane_id}',
                                  '-x', '150', '-y', '40', '-c', str(self.root),
                                  'pi --offline --no-session --provider offline-test --model question').split()
        control = t('new-window', '-dP', '-F', '#{window_id}', '-t', session + ':', 'sleep 120')
        t('set-option', '-g', 'monitor-bell', 'on')
        self.tmux.enable(pane)
        sidebar = next(p.id for p in self.tmux.panes(window) if p.sidebar)
        eventually(lambda: 'ready' in self.events(), 'Pi startup')
        t('send-keys', '-t', pane, 'test', 'Enter')
        eventually(lambda: 'Which fixture?' in t('capture-pane', '-pt', pane), 'open selector')
        eventually(lambda: 'attempted' in self.events(), 'desktop write attempt')

        def check(phase, native, *, peer=None):
            flags = t('display-message', '-pt', pane, '#{window_flags}')
            self.assertEqual('!' in flags, native)
            if phase == 'waiting':
                self.assertIn('Which fixture?', t('capture-pane', '-pt', pane))

            def matches():
                frame = self.snapshot()
                row = next((a for a in frame['agents'] if a['pane_id'] == pane), None)
                if row is None or row['phase'] != phase:
                    return False
                self.assertEqual(row['state'], 'attention' if phase == 'waiting' else 'working')
                if peer:
                    self.assertIn((peer, 'working'), [(a['pane_id'], a['state']) for a in frame['agents']])
                self.assertEqual(row['health'], 'current')
                self.assertEqual([(a['window_id'], a['visible']) for a in frame['alerts']],
                                 [(window, False)] if native else [])
                return True

            def sidebar_matches():
                rows = [line for line in t('capture-pane', '-pt', sidebar).splitlines() if '✦' in line]
                return (sum('▲' in line for line in rows) == int(phase == 'waiting')
                        and sum('♥' in line for line in rows) == int(phase == 'working') + int(bool(peer)))

            eventually(matches, f'{phase} wire facts and visibility')
            eventually(sidebar_matches, f'{phase} sidebar rows')
            self.assertEqual(json.loads(t('show-options', '-pqv', '-t', pane, '@workmux-agent'))['phase'], phase)
            self.assertEqual(self.events(), ['ready', 'attempted'] + (['answered'] if phase == 'working' else []))

        # A detached server retains bells even in its selected window. Clear
        # natively and recheck both selected and unselected, without a new event.
        eventually(lambda: '!' in t('display-message', '-pt', pane, '#{window_flags}'), 'native bell')
        check('waiting', True)
        t('select-window', '-t', control)
        check('waiting', True)
        t('select-window', '-t', window)
        # A second agent forces proof that the sidebar has sampled the cleared
        # flags, not just retained its last render from before selection.
        peer = t('split-window', '-dhP', '-F', '#{pane_id}', '-t', pane, 'sleep 120')
        self.tmux.report_agent_state(peer, 'working')
        check('waiting', False, peer=peer)
        t('select-window', '-t', control)
        check('waiting', False, peer=peer)
        t('send-keys', '-t', pane, 'Enter')
        eventually(lambda: 'answered' in self.events(), 'answer')
        check('working', False, peer=peer)
        (self.root / 'release').touch()
        eventually(lambda: self.events().count('attempted') == 2, 'independent settlement notification')
