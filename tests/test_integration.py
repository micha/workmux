"""Real tmux tests. Every test uses a private socket and cleans up its server."""

from concurrent.futures import ThreadPoolExecutor
import fcntl
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import pty
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest.mock import patch

from workmux.cli import main
from workmux.core import Tmux, WorkmuxError, quote_tmux
from workmux.integration import FOCUS_HOOK_OPTION
from workmux.layouts import LAYOUTS
from workmux.pi_reload import request_panes
from workmux.plugins import install_pi
from workmux.sidebar import sidebar_rows
from workmux.status import WindowIndicators
from workmux.teams import new_team, reset_team, team_status


def eventually(predicate, message="condition was not reached", timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = predicate()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError(message)


def pane_contains_any(tmux, pane, indicators):
    output = tmux.run("capture-pane", "-p", "-t", pane)
    return any(line.startswith(indicator + ' ') and '✦' in line
               for line in output.splitlines() for indicator in indicators)


@unittest.skipUnless(shutil.which("tmux"), "tmux is required for integration tests")
class TmuxIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="workmux-test-")
        # Native content shells must not read the developer's startup files.
        environment = patch.dict(os.environ, HOME=self.temporary.name,
                                 XDG_CONFIG_HOME=str(Path(self.temporary.name) / ".config"),
                                 XDG_RUNTIME_DIR=self.temporary.name,
                                 ENV=os.devnull, BASH_ENV=os.devnull, PS1="$ ")
        environment.start()
        self.addCleanup(environment.stop)
        # Deliberately exercise both tmux config and shell quoting.
        self.socket = str(Path(self.temporary.name) / "socket ' with spaces")
        self.tmux = Tmux(socket=self.socket)
        self.clients = []
        self.master_fds = []
        self.reader_threads = []
        self.stop_readers = threading.Event()

    def tearDown(self):
        # kill-server returns before every pane process finishes. In particular,
        # an installed sidebar may still create its private cache directory while
        # tempfile cleanup is traversing HOME. Wait for the known live leaders.
        pids = set()
        snapshot_error = None
        try:
            pids.update(int(pid) for pid in self.tmux.run(
                "list-panes", "-a", "-f", "#{!:#{pane_dead}}", "-F", "#{pane_pid}", missing_ok=True,
            ).splitlines() if pid.isdecimal())
        except WorkmuxError as error:
            if str(error) not in ("no current target", "server exited unexpectedly"):
                snapshot_error = error
        finally:
            try:
                self.tmux.run("kill-server", missing_ok=True)
            except WorkmuxError as error:
                if str(error) not in ("no current target", "server exited unexpectedly"):
                    snapshot_error = error
        for client in self.clients:
            try:
                client.wait(timeout=3)
            except subprocess.TimeoutExpired:
                client.kill()
                client.wait()
        self.stop_readers.set()
        for reader in self.reader_threads:
            reader.join(timeout=2)
        for fd in self.master_fds:
            os.close(fd)
        for pid in pids:
            def ended():
                try:
                    os.kill(pid, 0)
                    return False
                except ProcessLookupError:
                    return True
            eventually(ended, f"fixture pane process {pid} did not exit", timeout=5)
        self.temporary.cleanup()
        if snapshot_error:
            raise snapshot_error

    def session(self, name="project-a"):
        session = self.tmux.new_session(name, self.temporary.name)
        content = self.tmux.pane(session + ":")
        sidebar = next(pane for pane in self.tmux.panes(content.window) if pane.sidebar)
        return session, content, sidebar

    def test_slash_sessions_render_group_tree_and_navigation_skips_headers(self):
        first, _, _ = self.session('adzerk/ds-1141')
        middle, content, sidebar = self.session('micha/dml')
        last, _, _ = self.session('micha/workmux')
        self.tmux.run('select-pane', '-t', content.id, '-T', 'group-agent')
        self.tmux.report_agent_state(content.id, 'working', os.getpid())
        self.attach(middle)

        def tree_visible():
            lines = self.tmux.run('capture-pane', '-p', '-t', sidebar.id).splitlines()
            if '  adzerk' not in lines:
                return False
            start = lines.index('  adzerk')
            block = lines[start:start + 7]
            return (len(block) == 7
                    and block[:5] == ['  adzerk', '  └ 1:ds-1141', '', '  micha', ' ›├ 2:dml']
                    and block[5].startswith('♥ │ └ ✦ ') and block[5].endswith('group-agent')
                    and block[6] == '  └ 3:workmux')

        eventually(tree_visible, 'slash-delimited sessions did not render a grouped tree')
        self.assertEqual([session.id for session in self.tmux.sessions()], [first, middle, last])
        self.tmux.toggle_sidebar(content.id)
        # The first Down leaves the current agent for the next session, not a header.
        self.tmux.run('send-keys', '-t', sidebar.id, 'Down', 'Enter')
        eventually(lambda: self.tmux.run('display-message', '-p', '-F', '#{client_session}') == 'micha/workmux',
                   'grouped session navigation did not target the next session')
        last_content = self.tmux.pane(last + ':')
        last_sidebar = next(pane for pane in self.tmux.panes(last_content.window) if pane.sidebar)
        self.tmux.toggle_sidebar(last_content.id)
        self.tmux.run('send-keys', '-t', last_sidebar.id, 'Down', 'Enter')
        eventually(lambda: self.tmux.run('display-message', '-p', '-F', '#{client_session}') == 'adzerk/ds-1141',
                   'wrapped navigation selected a group header instead of the first session')

    @unittest.skipUnless(shutil.which("git"), "Git is optional")
    def test_sidebar_git_status_tracks_session_directory(self):
        directory = Path(self.temporary.name) / "repo space; $literal"
        directory.mkdir()
        environment = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

        def git(*args):
            subprocess.run(["git", "-C", str(directory), *args], check=True, env=environment,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        git("init", "-b", "main")
        session = self.tmux.new_session("git-project", str(directory))
        content = self.tmux.pane(session + ":")
        sidebar = next(pane for pane in self.tmux.panes(content.window) if pane.sidebar)
        self.attach(session)

        def shows(symbol, branch):
            output = self.tmux.run("capture-pane", "-p", "-t", sidebar.id)
            label = f"{symbol}›1:git-project"
            return any(line in (f"{label} {branch}", f"{label} ({branch})") for line in output.splitlines())

        eventually(lambda: shows(" ", "main"), "clean session row did not show its branch")
        git("symbolic-ref", "HEAD", "refs/heads/fix/npe")
        eventually(lambda: shows(" ", "fix/npe"), "session branch did not refresh")
        (directory / "new file").write_text("untracked")
        eventually(lambda: shows("~", "fix/npe"), "untracked file did not add a Git gutter indicator")
        (directory / "new file").unlink()
        eventually(lambda: shows(" ", "fix/npe"), "cleaning the repository did not clear the gutter")
        self.assertEqual(self.tmux.pane(content.id).id, content.id)

    @unittest.skipUnless(shutil.which("git"), "Git is optional")
    def test_nested_checkout_depth_option_updates_live_and_inherits(self):
        root = Path(self.temporary.name)
        directory = root / 'session'
        source = root / 'source'
        environment = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

        def git(directory, *args):
            subprocess.run(['git', '-C', str(directory), *args], env=environment, check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        for checkout in (directory, source):
            checkout.mkdir()
            git(checkout, 'init', '-b', 'main')
            git(checkout, 'config', 'user.name', 'Workmux Test')
            git(checkout, 'config', 'user.email', 'test@example.invalid')
            git(checkout, 'commit', '--allow-empty', '-m', 'initial')
        linked = directory / 'worktrees' / 'adzerk' / 'bifrost'
        linked.parent.mkdir(parents=True)
        git(source, 'worktree', 'add', '-b', 'feature', str(linked))
        session = self.tmux.new_session('nested', str(directory))
        self.tmux.run('set-option', '-g', '@workmux-checkout-max-depth', '2')
        content = self.tmux.pane(session + ':')
        sidebar = next(pane for pane in self.tmux.panes(content.window) if pane.sidebar)
        self.attach(session)
        capture = lambda: self.tmux.run('capture-pane', '-p', '-t', sidebar.id)
        self.assertEqual(self.tmux.sessions()[0].checkout_max_depth, 2)
        self.tmux.run('set-option', '-g', '@workmux-checkout-max-depth', '3')
        eventually(lambda: '⎇ bifrost' in capture(), timeout=10)
        self.tmux.run('set-option', '-t', session, '@workmux-checkout-max-depth', '0')
        eventually(lambda: '⎇ bifrost' not in capture())
        self.assertEqual(self.tmux.sessions()[0].checkout_max_depth, 0)
        self.tmux.run('set-option', '-u', '-t', session, '@workmux-checkout-max-depth')
        eventually(lambda: '⎇ bifrost' in capture(), timeout=10)
        self.assertEqual(self.tmux.sessions()[0].checkout_max_depth, 3)
        self.assertEqual({pane.id for pane in self.tmux.panes(content.window)},
                         {content.id, sidebar.id})
        agent = self.tmux.split(content.id, 'right')
        self.tmux.run('respawn-pane', '-k', '-t', content.id, 'sleep 60')
        self.tmux.run('respawn-pane', '-k', '-t', agent, 'sleep 60')
        self.tmux.run('select-pane', '-t', content.id, '-T', 'session-agent')
        self.tmux.run('select-pane', '-t', agent, '-T', 'worktree-agent')
        self.tmux.report_agent_state(content.id, 'working', os.getpid(), str(directory))
        self.tmux.report_agent_state(agent, 'working', os.getpid(), str(linked))
        eventually(lambda: '♥ └ ✦' in capture()
                   and 'worktree-agent' in capture() and 'session-agent' in capture())
        rows = sidebar_rows(self.tmux.sessions(), self.tmux.attention_windows(),
                            checkouts={session: (str(linked),)})
        self.assertTrue(next(row for row in rows if row.pane == agent).text.startswith('└'))
        self.assertTrue(next(row for row in rows if row.pane == content.id).text.startswith('├'))
        self.tmux.report_agent_state(agent, 'working', os.getpid(), str(directory))
        eventually(lambda: '│  └' not in capture() and 'worktree-agent' in capture())

    @unittest.skipUnless(shutil.which("git"), "Git is optional")
    def test_container_worktrees_lazy_windows_flat_agents_and_safe_removal(self):
        root = Path(self.temporary.name)
        source = root / 'source'
        job = root / 'job'
        source.mkdir()
        job.mkdir()
        linked = job / 'trees' / 'org' / "api ' $;"
        linked.parent.mkdir(parents=True)
        environment = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')

        def git(*args):
            return subprocess.run(['git', '-C', str(source), *args], env=environment, check=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout

        git('init', '-b', 'main')
        git('config', 'user.name', 'Workmux Test')
        git('config', 'user.email', 'test@example.invalid')
        git('commit', '--allow-empty', '-m', 'initial')
        git('worktree', 'add', '-b', 'feature', str(linked))
        (linked / 'untracked').write_text('changes')
        session = self.tmux.new_session('job', str(job))
        original = self.tmux.pane(session + ':')
        sidebar = next(pane for pane in self.tmux.panes(original.window) if pane.sidebar)
        self.attach(session)
        capture = lambda: self.tmux.run('capture-pane', '-p', '-t', sidebar.id)
        def shows_checkout(head):
            label = "~ └ ⎇ api ' $;"
            return {f"{label} {head}", f"{label} ({head})"}.intersection(capture().splitlines())

        eventually(lambda: shows_checkout('feature'),
                   'linked worktree was not discovered with its branch and Git status', timeout=10)
        self.assertIn(' ›1:job', capture().splitlines())
        git('-C', str(linked), 'checkout', '--detach')
        head = git('-C', str(linked), 'rev-parse', 'HEAD').decode().strip()[:7]
        eventually(lambda: shows_checkout(head), 'detached worktree did not show its short commit ID')
        self.assertEqual(len(self.tmux.run('list-windows', '-t', session).splitlines()), 1)
        self.tmux.toggle_sidebar(original.id)
        self.tmux.run('send-keys', '-t', sidebar.id, 'Down', 'Enter')
        try:
            content = eventually(lambda: (pane if (pane := self.tmux.pane(session + ':')).directory == str(linked)
                                         and not pane.sidebar else None), 'checkout window was not opened')
        except AssertionError:
            self.fail(f'Checkout window was not opened:\n{capture()}\n{self.tmux.pane(session + ":")}')
        self.assertEqual(self.tmux.checkout_windows()[(session, str(linked))], content.window)
        self.assertEqual(len(self.tmux.sessions()), 1)
        self.tmux.run('rename-window', '-t', content.window, 'renamed')
        self.tmux.select_checkout(session, str(linked), original.id)
        self.assertEqual(self.tmux.pane(session + ':').window, content.window)
        self.assertEqual(len(self.tmux.run('list-windows', '-t', session).splitlines()), 2)
        self.tmux.report_agent_state(content.id, 'working', os.getpid(), str(linked))
        self.tmux.select_window(session, original.window, content.id)
        eventually(lambda: '♥ └ ✦' in capture(), 'agent window was not a direct session child')
        git('worktree', 'remove', '--force', str(linked))
        eventually(lambda: "⎇ api ' $;" not in capture(), 'removed checkout remained listed', timeout=12)
        self.assertEqual(self.tmux.pane(content.id).window, content.window)
        self.assertTrue(pane_contains_any(self.tmux, sidebar.id, ('♥',)))
        with self.assertRaises(WorkmuxError):
            self.tmux.select_checkout(session, str(linked), original.id)
        self.assertEqual(len(self.tmux.run('list-windows', '-t', session).splitlines()), 2)

    @unittest.skipUnless(shutil.which("git"), "Git is optional")
    def test_checkout_selection_rechecks_containment_and_native_window_lifecycle(self):
        session, original, _ = self.session()
        directory = Path(self.temporary.name) / 'repo'
        directory.mkdir()
        subprocess.run(['git', 'init', '-b', 'main', str(directory)], check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1'))
        self.attach(session)
        self.tmux.select_checkout(session, str(directory), original.id)
        content = self.tmux.pane(session + ':')
        window = content.window
        self.tmux.run('kill-window', '-t', window)
        self.tmux.select_checkout(session, str(directory), original.id)
        self.assertNotEqual(self.tmux.pane(session + ':').window, window)
        with self.assertRaisesRegex(WorkmuxError, 'beneath'):
            self.tmux.select_checkout(session, self.temporary.name, original.id)
        plain = Path(self.temporary.name) / 'plain'
        plain.mkdir()
        with self.assertRaisesRegex(WorkmuxError, 'beneath'):
            self.tmux.select_checkout(session, str(plain), original.id)
        other = self.tmux.new_session('other', str(plain))
        self.tmux.select_checkout(session, str(directory), original.id)
        self.assertEqual(len(self.tmux.sessions()), 2)
        self.assertEqual(self.tmux.pane(session + ':').directory, str(directory))

    def test_reload_all_sidebars_preserves_panes_content_geometry_focus_and_zoom(self):
        self.socket = str(Path(self.temporary.name) / "reload ' $TOKEN ; socket")
        self.tmux = Tmux(socket=self.socket)
        first, content, sidebar = self.session('first')
        extra = self.tmux.new_window(content.id, 'extra')
        second, other, other_sidebar = self.session('second')
        plain = self.tmux.run('new-session', '-d', '-s', 'plain', '-P', '-F', '#{pane_id}')
        self.tmux.run('set-option', '-p', '-t', plain, '@workmux-sidebar', '1')
        self.attach(first)
        self.tmux.run('select-window', '-t', content.window)
        self.tmux.run('select-pane', '-t', content.id)
        # Replace one old command, and leave another sidebar dead. Reload must
        # supply the current installation's helper, not respawn the old command.
        self.tmux.run('respawn-pane', '-k', '-t', sidebar.id, 'sleep 600')
        self.tmux.run('set-option', '-w', '-t', other.window, 'remain-on-exit', 'on')
        self.tmux.run('respawn-pane', '-k', '-t', other_sidebar.id, 'exit 0')
        eventually(lambda: self.tmux.run('display-message', '-p', '-t', other_sidebar.id, '#{pane_dead}') == '1')
        self.tmux.run('select-pane', '-t', other_sidebar.id)
        self.tmux.run('resize-pane', '-Z', '-t', content.id)
        snapshot_format = '#{pane_id}\t#{pane_pid}\t#{pane_active}\t#{window_id}\t#{@workmux-sidebar}'

        def snapshot():
            return {fields[0]: fields[1:] for line in self.tmux.run('list-panes', '-a', '-F', snapshot_format).splitlines()
                    if (fields := line.split('\t'))}

        before = snapshot()
        windows = {fields[2] for fields in before.values()}
        layouts = {window: self.tmux.run('display-message', '-p', '-t', window,
                                         '#{window_layout}\t#{window_zoomed_flag}') for window in windows}
        self.assertEqual(self.tmux.reload_sidebars(), 3)
        after = snapshot()
        self.assertEqual(set(before), set(after))
        for pane, fields in before.items():
            owned = fields[3] == '1' and pane != plain
            if owned:
                self.assertNotEqual(fields[0], after[pane][0])
                self.assertEqual(self.tmux.run('display-message', '-p', '-t', pane, '#{pane_start_command}'),
                                 quote_tmux(self.tmux.helper('sidebar', 'run')))
            else:
                self.assertEqual(fields[0], after[pane][0])
            self.assertEqual(fields[1:], after[pane][1:])
        for window in windows:
            self.assertEqual(self.tmux.run('display-message', '-p', '-t', window,
                                           '#{window_layout}\t#{window_zoomed_flag}'), layouts[window])
        eventually(lambda: self.tmux.run('display-message', '-p', '-t', other_sidebar.id, '#{pane_dead}') == '0')
        eventually(lambda: '1:first' in self.tmux.run('capture-pane', '-p', '-t', sidebar.id))
        self.assertEqual(self.tmux.run('show-options', '-wqv', '-t', other.window, 'remain-on-exit'), 'on')

    def test_sidebar_reload_rechecks_ownership_after_snapshot(self):
        _, _, sidebar = self.session()
        old_pid = self.tmux.run('display-message', '-p', '-t', sidebar.id, '#{pane_pid}')
        real_run = self.tmux.run

        def changed_ownership(*args, **kwargs):
            result = real_run(*args, **kwargs)
            if args[0] == 'list-panes' and '#{@workmux}' in args[3]:
                real_run('set-option', '-pu', '-t', sidebar.id, '@workmux-sidebar')
            return result

        with patch.object(self.tmux, 'run', side_effect=changed_ownership):
            self.assertEqual(self.tmux.reload_sidebars(), 0)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', sidebar.id, '#{pane_pid}'), old_pid)

    def test_sidebar_reload_cli_without_an_attached_client(self):
        session, content, sidebar = self.session()
        old_content_pid = self.tmux.run('display-message', '-p', '-t', content.id, '#{pane_pid}')
        old_sidebar_pid = self.tmux.run('display-message', '-p', '-t', sidebar.id, '#{pane_pid}')
        with patch('sys.stdout') as stdout:
            self.assertEqual(main(['--socket', self.socket, 'sidebar', 'reload']), 0)
            self.assertIn('Reloaded 1 sidebar panes.', ''.join(call.args[0] for call in stdout.write.call_args_list))
        self.assertEqual(self.tmux.run('list-clients', '-t', session, '-F', '#{client_name}'), '')
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', content.id, '#{pane_pid}'), old_content_pid)
        self.assertNotEqual(self.tmux.run('display-message', '-p', '-t', sidebar.id, '#{pane_pid}'), old_sidebar_pid)

    def fake_team_pi(self, *, register_lead=False):
        directory = Path(self.temporary.name) / "fake ' Pi; bin"
        directory.mkdir()
        executable = directory / "pi"
        report_path = shlex.quote(self.temporary.name) + '/"$TMUX_PANE".pi'
        registration = '''if [ "$WORKMUX_TEAM_ROLE" = lead ]; then
    tmux -S "${TMUX%,*,*}" set-option -p -t "$TMUX_PANE" @workmux_team_registration "$WORKMUX_TEAM_LAUNCH_ID:$$"
fi''' if register_lead else ''
        executable.write_text(f'''#!/bin/sh
printf '%s\\n' "$PWD" "$PATH" "$WORKMUX_TEAM_ROLE" > {report_path}
{registration}
IFS= read -r input
''')
        executable.chmod(0o755)
        return executable

    def test_team_inserts_after_calling_window_and_closes_when_last_pi_exits(self):
        session, caller, _ = self.session()
        self.tmux.split(caller.id, "down")
        next_window = self.tmux.pane(self.tmux.new_window(caller.id, "next")).window
        self.tmux.run("select-window", "-t", caller.window, ";", "select-pane", "-t", caller.id)
        executable = self.fake_team_pi(register_lead=True)
        root = Path(self.temporary.name)
        directory = root / "repo space; ' $literal #{session_name};"
        name = "task space; ' \" $literal #{session_name} #(echo not-expanded) #[fg=red], é;"
        directory.mkdir()
        border = '#{?#{E:@workmux-team-role},[#{E:@workmux-team-role}],#{pane_title}}'
        self.tmux.run("set-option", "-g", "pane-border-status", "top", ";",
                      "set-option", "-g", "pane-border-format", border, ";",
                      "set-option", "-gw", "remain-on-exit", "on", ";",
                      "set-option", "-t", session, "renumber-windows", "off")
        pty_master, _, _ = self.attach(session)
        self.tmux.run("resize-pane", "-Z", "-t", caller.id)
        fmt = "#{window_id} #{window_layout} #{window_visible_layout} #{window_zoomed_flag} #{pane_id} #{pane_pid} #{pane_active}"
        original = self.tmux.run("list-panes", "-t", caller.window, "-F", fmt)
        returned = root / "original-shell-returned"
        stdout = root / "team-stdout"
        suffix = str(root / 'unused $literal "path";')
        command = (f"cd {shlex.quote(str(directory))} && "
                   f"PATH={shlex.quote(str(executable.parent))}:\"$PATH\":{shlex.quote(suffix)} "
                   f"workmux team new {shlex.quote(name)} > {shlex.quote(str(stdout))}; "
                   f"printf '%s' \"$?\" > {shlex.quote(str(returned))}\r")
        os.write(pty_master, command.encode())

        def started():
            reports = [report.read_text().splitlines() for report in root.glob("%*.pi")]
            return len(reports) == 3 and all(
                len(report) == 3 and report[0] == str(directory) and
                str(executable.parent) in report[1].split(os.pathsep) and report[1].endswith(f":{suffix}")
                for report in reports
            )

        eventually(lambda: returned.exists() and returned.read_text(), "calling shell did not resume")
        self.assertEqual(returned.read_text(), "0", self.tmux.run("capture-pane", "-p", "-t", caller.id))
        handle = json.loads(stdout.read_text())
        self.assertEqual(set(handle), {"window_id", "lead_pane_id", "lead_pid"})
        eventually(started, "the three panes did not start Pi with the caller's directory and PATH")
        self.assertEqual(self.tmux.pane(session + ":").id, caller.id)
        self.assertEqual(self.tmux.run("list-panes", "-t", caller.window, "-F", fmt), original)
        master = self.tmux.pane(handle["lead_pane_id"])
        self.assertEqual(master.window, handle["window_id"])
        self.assertEqual(handle["lead_pid"], int(self.tmux.run("display-message", "-p", "-t", master.id, "#{pane_pid}")))
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", master.id, "#{window_name}"), name)
        self.assertNotIn(master.window, (caller.window, next_window))
        indices = "#{window_index}:#{window_id}"
        self.assertEqual(self.tmux.run("list-windows", "-t", session, "-F", indices).splitlines(),
                         [f"0:{caller.window}", f"1:{master.window}", f"2:{next_window}"])
        geometry = self.tmux.run("list-panes", "-t", master.window, "-F",
                                 "#{pane_left} #{pane_width} #{pane_height} #{pane_id}")
        columns = sorted((int(x), int(width), int(height), pane)
                         for x, width, height, pane in (line.split() for line in geometry.splitlines()))
        self.assertEqual(len(columns), 4)
        sidebar, left, first, second = [column[3] for column in columns]
        self.assertTrue(self.tmux.pane(sidebar).sidebar)
        self.assertEqual(left, master.id)
        self.assertTrue(all(column[2] == columns[0][2] for column in columns))
        widths = [column[1] for column in columns[1:]]
        self.assertLessEqual(max(widths) - min(widths), 1)
        data = self.tmux.run("show-options", "-wqv", "-t", master.window, "@workmux-team")
        metadata = json.loads(data)
        self.assertEqual(metadata['panes'], [master.id, first, second])
        self.assertRegex(metadata['team']['id'], r'^[0-9a-f]{32}$')
        self.assertEqual(metadata['team']['directory'], str(directory))
        self.assertFalse(metadata['team']['retain_workers'])
        status = f"lead\t{master.id} (PID {handle['lead_pid']})\nteammate 1\t{first}\nteammate 2\t{second}"
        self.assertEqual(team_status(self.tmux, sidebar), status)
        self.assertEqual(team_status(self.tmux, sidebar, as_json=True), 'null')
        for pane, role, label in ((master.id, "lead", "lead"), (first, "teammate 1", "teammate 1"),
                                  (second, "teammate 2", "teammate 2")):
            self.assertEqual((root / f"{pane}.pi").read_text().splitlines()[2], role)
            self.assertEqual(self.tmux.run("display-message", "-p", "-t", pane, "#{E:pane-border-format}"),
                             f"[{label}]")
        for pane in (sidebar, caller.id):
            self.assertEqual(self.tmux.run("display-message", "-p", "-t", pane, "#{E:@workmux-team-role}"), "")

        self.tmux.run("select-window", "-t", master.window)
        self.tmux.run("send-keys", "-t", master.id, "done", "Enter")
        eventually(lambda: {pane.id for pane in self.tmux.panes(master.window)} == {sidebar, first, second})
        eventually(lambda: self.tmux.pane(session + ":").id == first,
                   "exiting the lead should focus the first teammate, not the sidebar")
        self.assertEqual(team_status(self.tmux, sidebar), status.replace(f"(PID {handle['lead_pid']})", "(missing)"))
        self.tmux.run("send-keys", "-t", first, "done", "Enter")
        eventually(lambda: self.tmux.pane(session + ":").id == second,
                   "exiting the active worker should focus the remaining worker")
        self.tmux.run("send-keys", "-t", second, "done", "Enter")
        eventually(lambda: master.window not in self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}"))
        self.assertEqual(self.tmux.run("list-windows", "-t", session, "-F", indices).splitlines(),
                         [f"0:{caller.window}", f"2:{next_window}"])
        self.assertEqual(self.tmux.run("show-options", "-gwv", "remain-on-exit"), "on")
        self.assertEqual(self.tmux.run("list-panes", "-t", caller.window, "-F", fmt), original)

    def test_team_kill_uses_calling_panes_window_even_when_it_is_not_active(self):
        session = self.tmux.run('new-session', '-dP', '-F', '#{session_id}', '-s', 'ordinary')
        keep = self.tmux.pane(session + ':')
        window = self.tmux.run('new-window', '-dP', '-F', '#{window_id}', '-t', session + ':')
        first = self.tmux.pane(window).id
        second = self.tmux.run('split-window', '-dP', '-F', '#{pane_id}', '-t', first)
        self.assertEqual(self.tmux.pane(session + ':').id, keep.id)

        result = self.team_cli(second, 'kill')

        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        self.assertEqual(self.tmux.run('list-windows', '-a', '-F', '#{window_id}'), keep.window)
        self.assertEqual(self.tmux.run('list-panes', '-a', '-F', '#{pane_id}'), keep.id)

    def test_team_kill_by_stable_id_removes_all_links_regardless_of_metadata(self):
        first = self.tmux.run('new-session', '-dP', '-F', '#{session_id}', '-s', 'first')
        second = self.tmux.run('new-session', '-dP', '-F', '#{session_id}', '-s', 'second')
        survivors = {self.tmux.pane(session + ':').window for session in (first, second)}
        window = self.tmux.run('new-window', '-dP', '-F', '#{window_id}', '-t', first + ':', '-n', 'original')
        self.tmux.run('set-option', '-w', '-t', window, '@workmux-team', 'not valid JSON', ';',
                      'set-option', '-w', '-t', window, '@workmux_team_id', 'stale owner', ';',
                      'rename-window', '-t', window, 'changed', ';',
                      'move-window', '-d', '-s', window, '-t', first + ':9', ';',
                      'link-window', '-d', '-s', window, '-t', second + ':')
        self.assertEqual(self.tmux.run('list-windows', '-a', '-F', '#{window_id}').splitlines().count(window), 2)
        env = {key: value for key, value in os.environ.items() if key not in ('TMUX', 'TMUX_PANE')}

        result = subprocess.run(['workmux', '--socket', self.socket, 'team', 'kill', '--window', window],
                                env=env, capture_output=True, text=True, timeout=5)

        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        self.assertEqual(set(self.tmux.run('list-windows', '-a', '-F', '#{window_id}').splitlines()), survivors)

    def test_team_kill_stale_ids_do_not_fall_back_to_matching_window_names(self):
        session = self.tmux.run('new-session', '-dP', '-F', '#{session_id}', '-s', 'survivor')
        keep = self.tmux.pane(session + ':')
        value = self.tmux.run('display-message', '-p', '-t', keep.id, '#{pid},#{s/^\\$//:session_id}')
        for absent in ('%98765', '@98765'):
            with self.subTest(absent=absent):
                self.tmux.run('rename-window', '-t', keep.window, absent)
                command = ['workmux', 'team', 'kill']
                env = dict(os.environ, TMUX=f'{self.socket},{value}', TMUX_PANE=keep.id)
                if absent.startswith('%'):
                    env['TMUX_PANE'] = absent
                else:
                    command.extend(['--window', absent])
                result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')
                self.assertIn(absent, result.stderr)
                self.assertEqual(self.tmux.run('list-windows', '-a', '-F', '#{window_id}'), keep.window)
                self.assertEqual(self.tmux.pane(keep.id).window, keep.window)

    def test_team_kill_does_not_inherit_a_pane_when_selecting_another_server(self):
        session = self.tmux.run('new-session', '-dP', '-F', '#{session_id}', '-s', 'current')
        keep = self.tmux.pane(session + ':')
        other_socket = str(Path(self.temporary.name) / 'other socket')
        other = Tmux(socket=other_socket)
        other_session = other.run('new-session', '-dP', '-F', '#{session_id}', '-s', 'other')
        try:
            duplicate = other.pane(other_session + ':')
            self.assertEqual((duplicate.id, duplicate.window), (keep.id, keep.window))
            spare = other.run('new-window', '-dP', '-F', '#{window_id}', '-t', other_session + ':')
            value = self.tmux.run('display-message', '-p', '-t', keep.id, '#{pid},#{s/^\\$//:session_id}')
            env = dict(os.environ, TMUX=f'{self.socket},{value}', TMUX_PANE=keep.id)
            command = ['workmux', '--socket', other_socket, 'team', 'kill']

            inherited = subprocess.run(command, env=env, capture_output=True, text=True, timeout=5)
            self.assertNotEqual(inherited.returncode, 0)
            self.assertIn('--window', inherited.stderr)
            self.assertEqual(other.pane(duplicate.id).window, duplicate.window)

            explicit = subprocess.run([*command, '--window', duplicate.window], env=env, capture_output=True,
                                      text=True, timeout=5)
            self.assertEqual((explicit.returncode, explicit.stdout, explicit.stderr), (0, '', ''))
            self.assertEqual(other.run('list-windows', '-a', '-F', '#{window_id}'), spare)
            self.assertEqual(self.tmux.run('list-windows', '-a', '-F', '#{window_id}'), keep.window)
        finally:
            other.run('kill-server', missing_ok=True)

    def registering_team_pi(self):
        root = Path(self.temporary.name)
        executable = self.fake_team_pi()
        pi = root / 'register pi.py'
        pi.write_text(f'''
import json, os, signal, subprocess, sys, time
from pathlib import Path
root = Path({str(root)!r})
pane = os.environ['TMUX_PANE']
launch = os.environ['WORKMUX_TEAM_LAUNCH_ID']
socket = os.environ['TMUX'].rsplit(',', 2)[0]
(root / (pane + '.args')).write_text(json.dumps(sys.argv[1:]))
(root / (pane + '.pid')).write_text(str(os.getpid()))
while not (root / (pane + '.allow')).exists():
    time.sleep(.02)
guard = '#{{&&:#{{==:#{{@workmux_team_expected_launch}},' + launch + '}},#{{==:#{{@workmux_team_registration}},}}}}'
subprocess.run(['tmux', '-S', socket, 'if-shell', '-F', '-t', pane, guard,
                'set-option -p -t ' + pane + ' @workmux_team_registration ' + launch + ':' + str(os.getpid())],
               check=True)
signal.pause()
''')
        executable.write_text(f'''#!/bin/sh
{shlex.quote(sys.executable)} {shlex.quote(str(pi))} "$@"
IFS= read -r input
''')
        return executable

    def background_lead(self, caller):
        windows = self.tmux.run('list-windows', '-t', caller.session, '-F', '#{window_id}').splitlines()
        if len(windows) == 2:
            window, = set(windows) - {caller.window}
            metadata = self.tmux.run('show-options', '-wqv', '-t', window, '@workmux-team')
            if metadata:
                return self.tmux.pane(json.loads(metadata)['panes'][0])

    def test_plain_team_discovers_registered_pi_children_without_waiting_for_teammates(self):
        session, caller, _ = self.session()
        root = Path(self.temporary.name)
        executable = self.registering_team_pi()
        name = 'Inspect all Pi argv'
        with patch.dict(os.environ, PATH=f'{executable.parent}{os.pathsep}{os.environ["PATH"]}'):
            create = self.team_cli(caller.id, 'new', name, asynchronous=True)
        try:
            master = eventually(lambda: self.background_lead(caller))
            (root / (master.id + '.allow')).touch()
            stdout, stderr = create.communicate(timeout=5)
            self.assertEqual((create.returncode, stderr), (0, ''))
        finally:
            if create.poll() is None:
                create.kill()
                create.communicate()
        handle = json.loads(stdout)
        self.assertEqual(handle['window_id'], master.window)
        self.assertEqual(handle['lead_pane_id'], master.id)
        _, first, second = json.loads(self.tmux.run('show-options', '-wqv', '-t', master.window,
                                                    '@workmux-team'))['panes']
        for pane, session_name in zip((master.id, first, second), (name, f'{name}-teammate1', f'{name}-teammate2')):
            report = root / (pane + '.args')
            self.assertEqual(json.loads(eventually(lambda: report.exists() and report.read_text())),
                             ['--name', session_name])
        expected = '@workmux_team_expected_launch'
        registration = '@workmux_team_registration'

        def register(pane):
            (root / (pane + '.allow')).touch()
            report = eventually(lambda: self.tmux.run('show-options', '-pqv', '-t', pane, registration))
            launch, pid = report.split(':')
            self.assertEqual(launch, self.tmux.run('show-options', '-pqv', '-t', pane, expected))
            self.assertNotEqual(pid, self.tmux.run('display-message', '-p', '-t', pane, '#{pane_pid}'))
            return report, int(pid)

        def status():
            result = self.team_cli(master.id, 'status', '--json')
            self.assertEqual((result.returncode, result.stderr), (0, ''))
            return json.loads(result.stdout)

        def idle_agents():
            snapshot = self.tmux.sidebar_snapshot()
            window = next((window for window in snapshot.activity.windows if window.id == master.window), None)
            if window is None:
                return []
            self.assertEqual((window.state, window.pane), ('idle', None))
            self.assertTrue(all(agent.state == 'idle' for agent in window.agents))
            return [agent.pane for agent in window.agents]

        self.assertEqual(self.tmux.pane(session + ':').id, caller.id)
        self.assertEqual(idle_agents(), [master.id])  # Startup registration needs no activity report.
        _, master_pid = register(master.id)
        self.assertEqual(handle['lead_pid'], master_pid)
        self.assertEqual(team_status(self.tmux, master.id).splitlines()[0], f'lead\t{master.id} (PID {master_pid})')
        self.assertIsNone(status())  # The lead is not part of the teammate pair.
        first_report, first_pid = register(first)
        self.assertIsNone(status())  # Never publish a partial pair.
        self.assertEqual(idle_agents(), [master.id, first])
        second_report, second_pid = register(second)
        self.assertEqual(idle_agents(), [master.id, first, second])
        pair = {'teammate 1': first_pid, 'teammate 2': second_pid}
        self.assertEqual(status(), pair)
        self.assertIn(f'teammate 1\t{first} (PID {first_pid})', team_status(self.tmux, master.id))
        self.tmux.run('rename-window', '-t', master.window, 'Renamed team', ';',
                      'move-window', '-d', '-s', master.window, '-t', session + ':9')
        for flags, expected_status in ((['--json'], pair), ([], team_status(self.tmux, master.id))):
            env = dict(os.environ)
            env.pop('TMUX', None)
            env.pop('TMUX_PANE', None)
            by_window = subprocess.run(['workmux', '--socket', self.socket, 'team', 'status',
                                        '--window', master.window, *flags], env=env, capture_output=True,
                                       text=True, timeout=5)
            self.assertEqual((by_window.returncode, by_window.stderr), (0, ''))
            self.assertEqual(json.loads(by_window.stdout) if flags else by_window.stdout.rstrip(), expected_status)
        self.assertEqual(self.tmux.pane(session + ':').id, caller.id)
        self.tmux.run('join-pane', '-hd', '-s', first, '-t', caller.id)
        self.assertIsNone(status())
        self.assertEqual(idle_agents(), [master.id, second])
        self.assertFalse(any(agent.pane == first for window in self.tmux.attention_windows()
                             for agent in window.agents))
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', first, '#{E:@workmux-team-role}'), '')
        self.tmux.run('join-pane', '-hd', '-s', first, '-t', second)
        self.assertEqual(status(), pair)
        self.assertEqual(idle_agents(), [master.id, first, second])  # Role order, not new pane order.
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', first, '#{E:@workmux-team-role}'),
                         'teammate 1')

        self.tmux.run('set-option', '-p', '-t', second, registration, '0' * 32 + f':{second_pid}')
        self.assertIsNone(status())
        self.assertEqual(idle_agents(), [master.id, first])
        self.tmux.run('set-option', '-p', '-t', second, registration, second_report)
        self.tmux.run('set-option', '-p', '-t', first, registration, first_report.split(':')[0] + f':{second_pid}')
        self.assertIsNone(status())  # A live Pi in another pane is not the worker.
        self.assertEqual(idle_agents(), [master.id, second])
        self.tmux.run('set-option', '-p', '-t', first, registration, first_report)
        self.assertEqual(status(), pair)
        os.kill(first_pid, signal.SIGTERM)
        eventually(lambda: status() is None)
        self.assertEqual(idle_agents(), [master.id, second])
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', first, '#{pane_dead}'), '0')
        self.tmux.run('respawn-pane', '-k', '-t', second, 'sleep 60')
        self.assertEqual(idle_agents(), [master.id])  # Retained registration cannot authorize a new job.

        before = self.tmux.run('list-panes', '-t', master.window, '-F', '#{pane_id} #{pane_pid}')
        self.assertEqual(self.team_cli(master.id, 'clear').returncode, 0)
        self.assertEqual(self.tmux.run('list-panes', '-t', master.window, '-F', '#{pane_id} #{pane_pid}'), before)
        self.assertEqual(idle_agents(), [])
        for pane in (master.id, first):
            for option in (expected, registration):
                self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, option), '')
        # Clearing assignments must preserve metadata in the repurposed pane.
        self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', second, registration), second_report)
        self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', second, expected), second_report.split(':')[0])

    def test_team_new_wait_returns_registered_lead_child_not_an_unrelated_pid(self):
        session, caller, _ = self.session()
        root = Path(self.temporary.name)
        executable = self.registering_team_pi()
        pi_args = ['--name', 'initial design', '', ';', '"\'\\\n$literal #{session_name} é']
        with patch.dict(os.environ, PATH=f'{executable.parent}{os.pathsep}{os.environ["PATH"]}'):
            create = self.team_cli(caller.id, 'new', 'Task title', '--', *pi_args, asynchronous=True)
        try:
            def launched_master():
                if pane := self.background_lead(caller):
                    pid_file = root / (pane.id + '.pid')
                    if pid_file.exists() and (pid := pid_file.read_text()):
                        return pane, int(pid)

            def pane_pid(pane):
                return int(self.tmux.run('display-message', '-p', '-t', pane, '#{pane_pid}'))

            master, pid = eventually(launched_master, 'master did not launch')
            self.assertNotEqual(pid, pane_pid(master.id))
            launch = self.tmux.run('show-options', '-pqv', '-t', master.id, '@workmux_team_expected_launch')
            self.assertRegex(launch, r'^[0-9a-f]{32}$')
            option = '@workmux_team_registration'
            for invalid in (f'{launch}:{pane_pid(caller.id)}', f'{"0" * 32}:{pid}'):
                self.tmux.run('set-option', '-p', '-t', master.id, option, invalid)
                with self.assertRaises(subprocess.TimeoutExpired):
                    create.wait(timeout=0.3)
            self.tmux.run('set-option', '-p', '-t', master.id, option, '')
            (root / (master.id + '.allow')).touch()
            stdout, stderr = create.communicate(timeout=5)
            self.assertEqual((create.returncode, stderr), (0, ''))
            self.assertEqual(json.loads(stdout), {'window_id': master.window, 'lead_pane_id': master.id, 'lead_pid': pid})
            self.assertEqual(self.tmux.pane(session + ':').id, caller.id)
            self.assertEqual(self.tmux.run('display-message', '-p', '-t', master.id, '#{window_name}'), 'Task title')
            self.assertEqual(self.team_cli(master.id, 'status', '--json').stdout, 'null\n')
            ids = json.loads(self.tmux.run('show-options', '-wqv', '-t', master.window, '@workmux-team'))['panes']
            expected = [pi_args, ['--name', 'Task title-teammate1'], ['--name', 'Task title-teammate2']]
            for pane, expected_args in zip(ids, expected):
                report = root / (pane + '.args')
                self.assertEqual(json.loads(eventually(lambda: report.exists() and report.read_text())), expected_args)
        finally:
            if create.poll() is None:
                create.kill()
            create.communicate()

    def test_team_new_wait_timeout_returns_handle_with_null_pid_and_leaves_window(self):
        session, caller, _ = self.session()
        executable = self.fake_team_pi()
        server = self.tmux.run('display-message', '-p', '-t', caller.id, '#{pid}')
        context = {'TMUX': f'{self.socket},{server},{session[1:]}', 'TMUX_PANE': caller.id}
        with (patch.dict(os.environ, context), patch('workmux.teams.shutil.which', return_value=str(executable)),
              patch('workmux.teams._START_TIMEOUT', 0.3), patch('sys.stdout', new_callable=io.StringIO) as stdout,
              patch('sys.stderr', new_callable=io.StringIO) as stderr):
            self.assertEqual(main(['team', 'new', 'Unregistered task']), 1)
        master = self.background_lead(caller)
        self.assertEqual(json.loads(stdout.getvalue()), {'window_id': master.window,
                                                         'lead_pane_id': master.id, 'lead_pid': None})
        self.assertRegex(stderr.getvalue().lower(), r'lead.*registration.*within')
        self.assertEqual(self.tmux.pane(session + ':').id, caller.id)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', master.id, '#{pane_dead}'), '0')
        self.assertEqual(len(self.tmux.panes(master.window)), 4)
        self.assertEqual(team_status(self.tmux, master.id).splitlines()[0], f'lead\t{master.id}')

    def test_team_new_wait_lead_exit_returns_handle_with_null_pid_and_leaves_teammates(self):
        session, caller, _ = self.session()
        executable = self.fake_team_pi()
        executable.write_text('''#!/bin/sh
if [ "$WORKMUX_TEAM_ROLE" = lead ]; then
    exit 23
fi
IFS= read -r input
''')
        with patch.dict(os.environ, PATH=f'{executable.parent}{os.pathsep}{os.environ["PATH"]}'):
            create = self.team_cli(caller.id, 'new', 'Lead exits', asynchronous=True)
        try:
            stdout, stderr = create.communicate(timeout=5)
            self.assertEqual(create.returncode, 1)
            self.assertRegex(stderr.lower(), r'lead.*(exit|missing)')
            windows = self.tmux.run('list-windows', '-t', session, '-F', '#{window_id}').splitlines()
            self.assertEqual(len(windows), 2)
            window, = set(windows) - {caller.window}
            master, *workers = json.loads(self.tmux.run('show-options', '-wqv', '-t', window,
                                                        '@workmux-team'))['panes']
            self.assertEqual(json.loads(stdout), {'window_id': window, 'lead_pane_id': master, 'lead_pid': None})
            self.assertEqual(self.tmux.pane(session + ':').id, caller.id)
            remaining = {pane.id for pane in self.tmux.panes(window) if not pane.sidebar}
            self.assertEqual(remaining, set(workers))
            self.assertEqual(team_status(self.tmux, workers[0]).splitlines()[0], f'lead\t{master} (missing)')
        finally:
            if create.poll() is None:
                create.kill()
            create.communicate()

    def test_team_refresh_updates_legacy_labels_and_clear_removes_either_version(self):
        _, lead, _ = self.session()
        first = self.tmux.split(lead.id, "right")
        second = self.tmux.split(first, "right")
        panes = [lead.id, first, second]
        data = json.dumps({"name": "Existing Team", "panes": panes,
                           "team": {"id": "a" * 32, "directory": self.temporary.name, "retain_workers": False}})
        legacy_labels = "".join("#{?#{==:#{s/^%//:pane_id}," + pane[1:] + "}," + role + ",}"
                                for pane, role in zip(panes, ("master", "slave 1", "slave 2")))
        pane_format = "#{@workmux-team-name}:#{E:@workmux-team-role}"
        snapshot_format = "#{pane_id} #{pane_pid}"
        before = self.tmux.run("list-panes", "-t", lead.window, "-F", snapshot_format)
        for refresh in (False, True):
            with self.subTest(refresh=refresh):
                self.tmux.run("set-option", "-w", "-t", lead.window, "@workmux-team", data, ";",
                              "set-option", "-w", "-t", lead.window, "@workmux-team-name", "Existing Team", ";",
                              "set-option", "-w", "-t", lead.window, "@workmux-team-role", legacy_labels)
                self.assertEqual(self.tmux.run("display-message", "-p", "-t", first, pane_format),
                                 "Existing Team:slave 1")
                if refresh:
                    self.assertEqual(main(["--socket", self.socket, "team", "refresh", "--pane", lead.id]), 0)
                    self.assertEqual(self.tmux.run("display-message", "-p", "-t", first, pane_format),
                                     ":teammate 1")
                self.assertEqual(team_status(self.tmux, lead.id),
                                 f"lead\t{lead.id}\nteammate 1\t{first}\nteammate 2\t{second}")
                self.assertEqual(main(["--socket", self.socket, "team", "clear", "--pane", lead.id]), 0)
                self.assertEqual(self.tmux.run("list-panes", "-t", lead.window, "-F", snapshot_format), before)
                self.assertEqual(self.tmux.run("display-message", "-p", "-t", first, pane_format), ":")

    def test_team_preflight_rejects_missing_pi_and_unmanaged_session(self):
        session, caller, _ = self.session()
        _, native = self.native_session()
        with self.assertRaisesRegex(WorkmuxError, "not managed by workmux"):
            new_team(self.tmux, native, 'Unmanaged task')
        with patch("workmux.teams.shutil.which", return_value=None):
            with self.assertRaisesRegex(WorkmuxError, "pi was not found"):
                new_team(self.tmux, caller.id, 'Missing Pi')
        self.assertEqual(self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}"), caller.window)

    def test_team_rolls_back_on_launch_failure_without_touching_caller(self):
        from workmux import teams

        session, caller, _ = self.session()
        executable = self.fake_team_pi()
        self.tmux.run("resize-pane", "-Z", "-t", caller.id)
        fmt = "#{window_layout} #{window_visible_layout} #{window_zoomed_flag} #{pane_id} #{pane_pid}"
        before = self.tmux.run("list-panes", "-t", caller.window, "-F", fmt)
        start = teams._checked
        launches = []

        def fail_second_launch(tmux, target, guard, action):
            if '"respawn-pane"' in action:
                self.assertEqual(tmux.pane(session + ":").id, caller.id)
                if launches:
                    raise WorkmuxError("test launch failure")
                launches.append(target)
            return start(tmux, target, guard, action)

        with (patch("workmux.teams.shutil.which", return_value=str(executable)),
              patch.object(teams, "_checked", side_effect=fail_second_launch)):
            with self.assertRaisesRegex(WorkmuxError, "test launch failure"):
                new_team(self.tmux, caller.id, 'Launch failure')
        self.assertEqual(len(launches), 1)
        self.assertEqual(self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}"), caller.window)
        self.assertEqual(self.tmux.run("list-panes", "-t", caller.window, "-F", fmt), before)
        self.assertEqual(self.tmux.pane(session + ":").id, caller.id)

    def test_team_rollback_preserves_foreign_content(self):
        from workmux import teams

        session, caller, _ = self.session()
        executable = self.fake_team_pi()
        start = teams._checked
        foreign = None

        def repurpose_before_launch(tmux, target, guard, action):
            nonlocal foreign
            if '"respawn-pane"' in action:
                tmux.run("respawn-pane", "-t", target, sys.executable, "-c", "import signal; signal.pause()")
                foreign = tmux.run("display-message", "-p", "-t", target, "#{pane_id}")
            return start(tmux, target, guard, action)

        with (patch("workmux.teams.shutil.which", return_value=str(executable)),
              patch.object(teams, "_checked", side_effect=repurpose_before_launch)):
            with self.assertRaisesRegex(WorkmuxError, "changed during the operation"):
                new_team(self.tmux, caller.id, 'Foreign content')
        self.assertIsNotNone(foreign)
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", foreign, "#{pane_dead}"), "0")
        self.assertEqual(self.tmux.pane(session + ":").id, caller.id)

    def managed_team(self, initial='design', *, attach=False, master_args=()):
        if sys.platform != 'linux' or not hasattr(os, 'pidfd_open'):
            self.skipTest('managed teams require Linux pidfds')
        root = Path(self.temporary.name)
        master_script = root / 'stand-in master.py'
        master_script.write_text(f'''
import json, os, subprocess, sys
from pathlib import Path
root = Path({str(root)!r})
pane = os.environ['TMUX_PANE']
launch = os.environ['WORKMUX_TEAM_LAUNCH_ID']
(root / 'master-args').write_text(json.dumps(sys.argv[1:]))
(root / 'master-pi').write_text(str(os.getpid()))
subprocess.run(['tmux', '-S', os.environ['TMUX'].rsplit(',', 2)[0], 'set-option', '-p', '-t', pane,
                '@workmux_team_registration', launch + ':' + str(os.getpid())], check=True)
for line in sys.stdin:
    result = subprocess.run(line, shell=True, capture_output=True, text=True)
    (root / 'master-result').write_text(json.dumps([result.returncode, result.stdout, result.stderr]))
''')
        directory = root / "repo space; ' $literal #{session_name};"
        config = directory / '.workmux' / 'config.toml'
        config.parent.mkdir(parents=True)
        pi = root / 'stand-in pi.py'
        pi.write_text(f'''
import os, signal, subprocess, time
from pathlib import Path
root = Path({str(root)!r})
pane = os.environ['TMUX_PANE']
role = os.environ['WORKMUX_TEAM_ROLE']
launch = os.environ['WORKMUX_TEAM_LAUNCH_ID']
socket = os.environ['TMUX'].rsplit(',', 2)[0]
profile = os.environ['WORKMUX_TEAM_PROFILE']
if profile == 'slow':
    while not (root / 'allow-registration').exists():
        time.sleep(.02)
if profile == 'unregistered':
    signal.pause()
if profile == 'stubborn' and role == 'teammate 1':
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
guard = '#{{&&:#{{==:#{{@workmux_team_expected_launch}},' + launch + '}},#{{==:#{{@workmux_team_registration}},}}}}'
subprocess.run(['tmux', '-S', socket, 'if-shell', '-F', '-t', pane, guard,
                'set-option -p -t ' + pane + ' @workmux_team_registration ' + launch + ':' + str(os.getpid())],
               check=True)
signal.pause()
''')
        # Keep the pane leader and registering Pi process distinct.
        worker_script = root / "start; ' $worker #{window_name}.py"
        worker_script.write_text(f'''
import json, os, subprocess, sys
from pathlib import Path
root = Path({str(root)!r})
role = os.environ['WORKMUX_TEAM_ROLE']
launch = os.environ['WORKMUX_TEAM_LAUNCH_ID']
profile = os.environ['WORKMUX_TEAM_PROFILE']
record = root / (launch + '.launch')
temporary = record.with_suffix('.tmp')
temporary.write_text(json.dumps([role, [profile, *sys.argv[1:]], os.getcwd(), os.getpid()]))
temporary.replace(record)
if profile == 'partial' and role == 'teammate 2':
    sys.exit(23)
raise SystemExit(subprocess.call([sys.executable, {str(pi)!r}, *sys.argv[1:]]))
''')

        def definition(name, script):
            command = shlex.join(('exec', sys.executable, str(script))) + ' "$@"'
            return f'[team.profiles.{json.dumps(name)}]\ncommand = {json.dumps(command)}\n'

        profiles = ('design', 'partial', 'unregistered', 'stubborn', 'slow', 'other', ';',
                    'implementation', 'first-attempt', 'retry', 'never-started')
        config.write_text(definition('lead', master_script) + ''.join(
            definition(name, worker_script) for name in profiles
        ))
        session, caller, _ = self.session()
        fmt = '#{pane_id} #{pane_pid} #{window_layout}'
        before = self.tmux.run('list-panes', '-t', caller.window, '-F', fmt)
        team_name = 'Managed task'
        result = self.team_cli(caller.id, 'new', '--profile', 'lead', team_name, '--', *master_args, cwd=directory)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        handle = json.loads(result.stdout)
        master = self.tmux.pane(handle['lead_pane_id'])
        self.assertEqual(handle, {'window_id': master.window, 'lead_pane_id': master.id,
                                  'lead_pid': int((root / 'master-pi').read_text())})
        self.assertEqual(self.tmux.pane(session + ':').id, caller.id)
        self.assertNotEqual(master.window, caller.window)
        self.assertEqual(self.tmux.run('list-panes', '-t', caller.window, '-F', fmt), before)
        self.assertEqual(team_status(self.tmux, master.id, as_json=True), 'null')
        metadata = json.loads(self.tmux.run('show-options', '-wqv', '-t', master.window, '@workmux-team'))
        self.assertEqual(metadata['panes'][0], master.id)
        result = self.team_cli(master.id, 'reset', '--profile', initial, 'Initial phase')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(json.loads(result.stdout), json.loads(team_status(self.tmux, master.id, as_json=True)))
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', master.id, '#{window_name}'), team_name)
        terminal = self.attach(session)[0] if attach else None
        return master, terminal, metadata['panes'][1:], directory

    def team_cli(self, pane, *args, asynchronous=False, cwd=None):
        value = self.tmux.run('display-message', '-p', '-t', pane, '#{pid},#{s/^\\$//:session_id}')
        env = dict(os.environ, TMUX=f'{self.socket},{value}', TMUX_PANE=pane)
        options = dict(env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, text=True)
        command = ['workmux', 'team', *args]
        return subprocess.Popen(command, **options) if asynchronous else subprocess.run(command, timeout=15, **options)

    @unittest.skipUnless(sys.platform == 'linux' and hasattr(os, 'pidfd_open'), 'managed teams require Linux pidfds')
    def test_project_profiles_start_with_reserved_workers_and_switch_in_place(self):
        session, caller, _ = self.session()
        cwd = Path(self.temporary.name) / "project with $ ; ' #{session_id}"
        config = cwd / '.workmux' / 'config.toml'
        config.parent.mkdir(parents=True)
        shell_value = "one literal value; ' $ "
        self.tmux.run('set-environment', '-t', session, 'TEAM_TEST_VALUE', shell_value)
        pi = cwd / 'fake profile pi.py'
        pi.write_text('''
import json, os, signal, subprocess, sys
from pathlib import Path
role = os.environ['WORKMUX_TEAM_ROLE']
profile = os.environ['WORKMUX_TEAM_PROFILE']
Path(f'{role}-{profile}.json').write_text(json.dumps([os.getpid(), sys.argv[1:], os.getcwd()]))
if profile == 'broken':
    sys.exit(23)
pane = os.environ['TMUX_PANE']
launch = os.environ['WORKMUX_TEAM_LAUNCH_ID']
command = ['tmux', '-S', os.environ['TMUX'].rsplit(',', 2)[0], 'set-option', '-p', '-t', pane]
if profile == 'design':
    mounts = {'read-only': [os.getcwd()], 'read-write': ['notes/with space']}
    subprocess.run([*command, '@workmux_team_mounts', json.dumps(mounts)], check=True)
subprocess.run([*command, '@workmux_team_registration', f'{launch}:{os.getpid()}'], check=True)
signal.pause()
''')
        command = f'exec {shlex.quote(sys.executable)} {shlex.quote(str(pi))} "$0" "$TEAM_TEST_VALUE" "$@"'
        profile_args = [os.path.abspath(shutil.which('sh')), shell_value]

        def profile(name):
            return f'[team.profiles.{name}]\ncommand = {json.dumps(command)}\n'

        def read_report(role, name):
            report = cwd / f'{role}-{name}.json'
            return json.loads(eventually(lambda: report.exists() and report.read_text()))

        def cli(pane, *args, path=cwd):
            result = self.team_cli(pane, *args, cwd=path)
            self.assertEqual((result.returncode, result.stderr), (0, ''))
            return result.stdout

        before = self.tmux.run('list-windows', '-t', session, '-F', '#{window_id}')
        config.write_text('[malformed')
        result = self.team_cli(caller.id, 'new', '--profile', 'lead', 'Task title', cwd=cwd)
        self.assertIn('Cannot load team profiles', result.stderr)
        config.write_text(profile('design'))
        result = self.team_cli(caller.id, 'new', '--profile', 'lead', 'Task title', cwd=cwd)
        self.assertIn("No team profile 'lead'", result.stderr)
        self.assertEqual(self.tmux.run('list-windows', '-t', session, '-F', '#{window_id}'), before)
        config.write_text(''.join(map(profile, ('lead', 'design', 'broken'))))
        master_args = ['--session', 'old session.jsonl', '$master #{pane_id};']
        handle = json.loads(cli(caller.id, 'new', '--profile', 'lead', 'Task title', '--', *master_args))
        self.assertEqual(self.tmux.pane(session + ':').id, caller.id)
        master = self.tmux.pane(handle['lead_pane_id'])
        fmt = '#{pane_id} #{pane_left} #{pane_width}'
        layout = self.tmux.run('list-panes', '-t', master.window, '-F', fmt)
        master_pid, args, directory = read_report('lead', 'lead')
        self.assertEqual(handle, {'window_id': master.window, 'lead_pane_id': master.id, 'lead_pid': master_pid})
        self.assertEqual((args, directory), ([*profile_args, *master_args], str(cwd)))
        reserved = cli(master.id, 'status')
        self.assertIn(f'PID {master_pid}', reserved.splitlines()[0])
        self.assertIn('profile "lead"', reserved)
        self.assertEqual(reserved.count('reserved; not started'), 2)
        self.assertEqual(list(cwd.glob('teammate*.json')), [])
        self.assertEqual(cli(master.id, 'status', '--json'), 'null\n')

        worker_args = ['--', '--resume', '', '\n; "\' $ #{pane_id}']
        phase = "Design review ' $ ;"
        pair = json.loads(cli(master.id, 'reset', '--profile', 'design', phase, '--', *worker_args, path=cwd.parent))
        for index, role in enumerate(('teammate 1', 'teammate 2'), 1):
            expected_args = [*profile_args, '--name', f'{phase}-teammate{index}', *worker_args]
            self.assertEqual(read_report(role, 'design'), [pair[role], expected_args, str(cwd)])
        status = cli(master.id, 'status')
        self.assertEqual(status.count('profile "design"'), 2)
        self.assertEqual(status.count('read-only: ' + json.dumps(str(cwd))), 2)
        self.assertEqual(status.count('read-write: "notes/with space"'), 2)
        self.assertIn(json.dumps(str(config)), status)

        # A bwrap lead may be unable to read siblings' /proc environments.
        real_read = Path.read_bytes

        def without_environ(path):
            if path.name == 'environ' and path.parent.parent == Path('/proc'):
                raise PermissionError(path)
            return real_read(path)

        with patch.object(Path, 'read_bytes', without_environ):
            self.assertEqual(json.loads(team_status(self.tmux, master.id, as_json=True)), pair)
            first = json.loads(self.tmux.run('show-options', '-wqv', '-t', master.window, '@workmux-team'))['panes'][1]
            option = '@workmux_team_registration'
            previous = self.tmux.run('show-options', '-pqv', '-t', first, option)
            self.tmux.run('set-option', '-p', '-t', first, option, previous.split(':')[0] + f':{master_pid}')
            self.assertEqual(team_status(self.tmux, master.id, as_json=True), 'null')
            self.tmux.run('set-option', '-p', '-t', first, option, previous)

        config.write_text('[malformed')
        result = self.team_cli(master.id, 'reset', '--profile', 'broken', 'Broken phase', cwd=cwd.parent)
        self.assertIn('Cannot load team profiles', result.stderr)
        self.assertEqual(json.loads(cli(master.id, 'status', '--json')), pair)
        config.write_text(''.join(map(profile, ('lead', 'broken', 'build'))))
        result = self.team_cli(master.id, 'reset', '--profile', 'broken', 'Broken phase', cwd=cwd.parent)
        self.assertEqual((result.returncode, result.stdout), (1, ''))
        self.assertIn('Worker startup failed', result.stderr)
        self.assertEqual(cli(master.id, 'status', '--json'), 'null\n')

        new_pair = json.loads(cli(master.id, 'reset', '--profile', 'build', 'Resume phase', '--', '-r', path=cwd.parent))
        self.assertTrue(set(pair.values()).isdisjoint(new_pair.values()))
        for role, pid in new_pair.items():
            self.assertEqual(read_report(role, 'build'), [pid, [*profile_args, '-r'], str(cwd)])
        status = cli(master.id, 'status')
        self.assertNotIn('read-only:', status)
        self.assertNotIn('read-write:', status)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', master.id, '#{window_name}'), 'Task title')
        self.assertEqual(self.tmux.run('list-panes', '-t', master.window, '-F', fmt), layout)
        self.assertEqual(int(self.tmux.run('display-message', '-p', '-t', master.id, '#{pane_pid}')), master_pid)

    def resettable_team(self, *, profile_origin=False):
        if sys.platform != 'linux' or not hasattr(os, 'pidfd_open'):
            self.skipTest('team reset requires Linux pidfds')
        root = Path(self.temporary.name)
        directory = root / "reset project ' ; $ #{pane_id}"
        config = directory / '.workmux' / 'config.toml'
        config.parent.mkdir(parents=True)
        executable = self.fake_team_pi()
        script = root / 'reset pi.py'
        script.write_text(f'''
import json, os, signal, subprocess, sys
from pathlib import Path
root = Path({str(root)!r})
pane = os.environ['TMUX_PANE']
launch = os.environ['WORKMUX_TEAM_LAUNCH_ID']
profile = os.environ.get('WORKMUX_TEAM_PROFILE', '')
record = [os.environ['WORKMUX_TEAM_ROLE'], sys.argv[1:], os.getcwd(), os.getpid(), profile]
(root / (launch + '.json')).write_text(json.dumps(record))
command = ['tmux', '-S', os.environ['TMUX'].rsplit(',', 2)[0], 'set-option', '-p', '-t', pane]
if profile:
    subprocess.run([*command, '@workmux_team_mounts', json.dumps({{'read-only': [os.getcwd()]}})], check=True)
subprocess.run([*command, '@workmux_team_registration', launch + ':' + str(os.getpid())], check=True)
signal.pause()
''')
        executable.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))} "$@"\n')
        path = patch.dict(os.environ, PATH=f'{executable.parent}{os.pathsep}{os.environ["PATH"]}')
        path.start()
        self.addCleanup(path.stop)
        definition = 'command = \'exec pi "$@"\'\n'
        config.write_text('[team.profiles.lead]\n' + definition + '[team.profiles.design]\n' + definition
                          if profile_origin else '[malformed')
        session, caller, _ = self.session()
        options = ('--profile', 'lead') if profile_origin else ()
        lead_args = ('--name', 'Original lead', '--append-system-prompt', 'lead-only value')
        created = self.team_cli(caller.id, 'new', *options, 'Original task', '--', *lead_args, cwd=directory)
        self.assertEqual((created.returncode, created.stderr), (0, ''))
        handle = json.loads(created.stdout)
        lead = self.tmux.pane(handle['lead_pane_id'])
        ids = json.loads(self.tmux.run('show-options', '-wqv', '-t', lead.window, '@workmux-team'))['panes']
        self.assertEqual(self.tmux.pane(session + ':').id, caller.id)
        return lead, ids[1:], directory, config, handle

    def reset_launch_record(self, pane):
        token = self.tmux.run('show-options', '-pqv', '-t', pane, '@workmux_team_expected_launch')
        record = Path(self.temporary.name) / (token + '.json')
        return json.loads(eventually(lambda: record.exists() and record.read_text()))

    def test_plain_team_resets_plain_profile_plain_without_changing_lead_or_layout(self):
        lead, workers, directory, config, handle = self.resettable_team()
        initial = json.loads(eventually(lambda: (value := team_status(self.tmux, lead.id, as_json=True)) != 'null'
                                      and value))
        self.assertEqual(self.tmux.run('show-options', '-wqv', '-t', lead.window, '@workmux_team_generation'), '')
        fmt = '#{pane_id} #{pane_left} #{pane_width} #{pane_active} #{window_layout} #{window_zoomed_flag}'
        self.tmux.run('resize-pane', '-Z', '-t', lead.id)
        before = self.tmux.run('list-panes', '-t', lead.window, '-F', fmt)
        args = ('--append-system-prompt', "literal ; $ ' #{pane_id}", '', '--', '--resume')
        plain = self.team_cli(lead.id, 'reset', 'Plain phase', '--', *args, cwd=directory.parent)
        self.assertEqual((plain.returncode, plain.stderr), (0, ''))
        previous = json.loads(plain.stdout)
        self.assertTrue(set(initial.values()).isdisjoint(previous.values()))
        for index, pane in enumerate(workers, 1):
            self.assertEqual(self.reset_launch_record(pane),
                             [f'teammate {index}', ['--name', f'Plain phase-teammate{index}', *args],
                              str(directory), previous[f'teammate {index}'], ''])
        config.write_text('[team.profiles.design]\ncommand = \'exec pi "$@"\'\n')
        profiled = self.team_cli(lead.id, 'reset', '--profile', 'design', 'Profile phase')
        self.assertEqual((profiled.returncode, profiled.stderr), (0, ''))
        profile_pair = json.loads(profiled.stdout)
        self.assertTrue(set(previous.values()).isdisjoint(profile_pair.values()))
        self.assertEqual(team_status(self.tmux, lead.id).count('profile "design"'), 2)
        self.assertEqual(team_status(self.tmux, lead.id).count('read-only:'), 2)
        config.write_text('[malformed')
        # Omission does not reuse the preceding profile or even parse its config.
        with patch.dict(os.environ, WORKMUX_TEAM_PROFILE='stale lead profile'):
            final = self.team_cli(lead.id, 'reset', 'Plain again', '--', '--resume', cwd=directory.parent)
        self.assertEqual((final.returncode, final.stderr), (0, ''))
        pair = json.loads(final.stdout)
        self.assertEqual(pair, json.loads(team_status(self.tmux, lead.id, as_json=True)))
        self.assertTrue(set(profile_pair.values()).isdisjoint(pair.values()))
        status = team_status(self.tmux, lead.id)
        self.assertNotIn('profile "design"', status)
        self.assertNotIn('read-only:', status)
        for index, pane in enumerate(workers, 1):
            self.assertEqual(self.reset_launch_record(pane),
                             [f'teammate {index}', ['--resume'], str(directory), pair[f'teammate {index}'], ''])
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, 'remain-on-exit'), 'off')
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, '@workmux_team_profile'), '')
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, '@workmux_team_mounts'), '')
        self.assertEqual(self.tmux.run('list-panes', '-t', lead.window, '-F', fmt), before)
        self.assertEqual(int(self.tmux.run('display-message', '-p', '-t', lead.id, '#{pane_pid}')), handle['lead_pid'])
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', lead.id, '#{window_name}'), 'Original task')

    def test_plain_clear_preserves_processes_and_edited_retention(self):
        lead, workers, _, _, _ = self.resettable_team()
        eventually(lambda: team_status(self.tmux, lead.id, as_json=True) != 'null')
        self.tmux.run('set-option', '-p', '-t', workers[0], 'remain-on-exit', 'on')
        for pane in (lead.id, *workers):
            self.tmux.run('set-option', '-p', '-t', pane, '@workmux_team_context', 'stale utilization')
        fmt = '#{pane_id} #{pane_pid} #{remain-on-exit}'
        before = self.tmux.run('list-panes', '-t', lead.window, '-F', fmt)
        cleared = self.team_cli(lead.id, 'clear')
        self.assertEqual((cleared.returncode, cleared.stdout, cleared.stderr), (0, '', ''))
        self.assertEqual(self.tmux.run('list-panes', '-t', lead.window, '-F', fmt), before)
        for pane in (lead.id, *workers):
            for option in ('@workmux_team_expected_launch', '@workmux_team_registration', '@workmux_team_owner',
                           '@workmux_team_leader', '@workmux_team_start', '@workmux_team_profile', '@workmux_team_mounts',
                           '@workmux_team_context'):
                self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, option), '')
        self.assertEqual(self.tmux.run('show-options', '-wqv', '-t', lead.window, '@workmux-team'), '')
        self.assertEqual(self.tmux.run('show-options', '-wqv', '-t', lead.window, '@workmux_team_id'), '')

    def test_plain_failed_reset_clear_releases_worker_retention_but_preserves_edited_lead(self):
        lead, workers, _, config, _ = self.resettable_team()
        eventually(lambda: team_status(self.tmux, lead.id, as_json=True) != 'null')
        config.write_text('[team.profiles.broken]\ncommand = "exit 23"\n')
        failed = self.team_cli(lead.id, 'reset', '--profile', 'broken', 'Failed phase')
        self.assertEqual((failed.returncode, failed.stdout), (1, ''))
        self.tmux.run('set-option', '-p', '-t', lead.id, 'remain-on-exit', 'on')
        before = self.tmux.run('list-panes', '-t', lead.window, '-F', '#{pane_id} #{pane_pid}')
        cleared = self.team_cli(lead.id, 'clear')
        self.assertEqual((cleared.returncode, cleared.stdout, cleared.stderr), (0, '', ''))
        self.assertEqual(self.tmux.run('list-panes', '-t', lead.window, '-F', '#{pane_id} #{pane_pid}'), before)
        self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', lead.id, 'remain-on-exit'), 'on')
        for pane in workers:
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, 'remain-on-exit'), '')

    def test_plain_origin_failed_profile_reset_retains_slots_for_plain_retry(self):
        lead, workers, _, config, _ = self.resettable_team()
        eventually(lambda: team_status(self.tmux, lead.id, as_json=True) != 'null')
        config.write_text('[team.profiles.broken]\ncommand = "exit 23"\n')
        failed = self.team_cli(lead.id, 'reset', '--profile', 'broken', 'Broken phase')
        self.assertEqual((failed.returncode, failed.stdout), (1, ''))
        self.assertIn('Worker startup failed', failed.stderr)
        self.assertEqual(team_status(self.tmux, lead.id, as_json=True), 'null')
        for pane in workers:
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, 'remain-on-exit'), 'on')
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, '@workmux_team_expected_launch'), '')
        config.write_text('[malformed')
        retry = self.team_cli(lead.id, 'reset', 'Plain recovery')
        self.assertEqual((retry.returncode, retry.stderr), (0, ''))
        self.assertEqual(json.loads(retry.stdout), json.loads(team_status(self.tmux, lead.id, as_json=True)))
        for pane in workers:
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, 'remain-on-exit'), 'off')
            self.assertEqual(self.reset_launch_record(pane)[-1], '')

    def test_plain_reset_interruption_after_pending_commit_keeps_both_slots_retryable(self):
        lead, workers, _, _, _ = self.resettable_team()
        initial = json.loads(eventually(lambda: (value := team_status(self.tmux, lead.id, as_json=True)) != 'null'
                                      and value))
        code = '''
import os, signal, sys
from workmux import teams
from workmux.core import Tmux
def interrupt_before_closing_registration(*args):
    os.kill(os.getpid(), signal.SIGKILL)
teams._close_registration = interrupt_before_closing_registration
teams.reset_team(Tmux(socket=sys.argv[1]), sys.argv[2], None, 'Interrupted plain phase')
'''
        interrupted = subprocess.run([sys.executable, '-c', code, self.socket, lead.id],
                                     capture_output=True, text=True, timeout=8)
        self.assertEqual((interrupted.returncode, interrupted.stdout, interrupted.stderr), (-signal.SIGKILL, '', ''))
        self.assertEqual(team_status(self.tmux, lead.id, as_json=True), 'null')
        for pane in workers:
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, 'remain-on-exit'), 'on')
            self.assertEqual(self.tmux.run('display-message', '-p', '-t', pane, '#{pane_dead}'), '0')
        retry = self.team_cli(lead.id, 'reset', 'Recovered plain phase')
        self.assertEqual((retry.returncode, retry.stderr), (0, ''))
        self.assertTrue(set(initial.values()).isdisjoint(json.loads(retry.stdout).values()))
        for pane in workers:
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, 'remain-on-exit'), 'off')

    def test_profile_origin_reserved_workers_can_reset_plain_and_keep_retryable_slots(self):
        lead, workers, directory, config, handle = self.resettable_team(profile_origin=True)
        self.assertEqual(team_status(self.tmux, lead.id).count('reserved; not started'), 2)
        config.write_text('[malformed')
        result = self.team_cli(lead.id, 'reset', 'Plain reserved', cwd=directory.parent)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        pair = json.loads(result.stdout)
        for index, pane in enumerate(workers, 1):
            self.assertEqual(self.reset_launch_record(pane),
                             [f'teammate {index}', ['--name', f'Plain reserved-teammate{index}'],
                              str(directory), pair[f'teammate {index}'], ''])
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, 'remain-on-exit'), 'on')
        os.kill(pair['teammate 1'], signal.SIGTERM)
        eventually(lambda: self.tmux.run('display-message', '-p', '-t', workers[0], '#{pane_dead}') == '1')
        self.assertEqual(team_status(self.tmux, lead.id, as_json=True), 'null')
        retry = self.team_cli(lead.id, 'reset', 'Plain retry', '--', '--name', 'Both workers')
        self.assertEqual((retry.returncode, retry.stderr), (0, ''))
        self.assertTrue(set(pair.values()).isdisjoint(json.loads(retry.stdout).values()))
        for pane in workers:
            self.assertEqual(self.reset_launch_record(pane)[1], ['--name', 'Both workers'])
        self.assertEqual(int(self.tmux.run('display-message', '-p', '-t', lead.id, '#{pane_pid}')), handle['lead_pid'])

    def test_plain_reset_preflight_preserves_workers_for_missing_pi_directory_and_foreign_panes(self):
        lead, workers, directory, _, _ = self.resettable_team()
        eventually(lambda: team_status(self.tmux, lead.id, as_json=True) != 'null')
        fmt = '#{pane_id} #{pane_pid} #{pane_start_command} #{@workmux_team_registration}'
        before = self.tmux.run('list-panes', '-t', lead.window, '-F', fmt)
        with patch('workmux.teams.shutil.which', return_value=None):
            with self.assertRaisesRegex(WorkmuxError, 'pi was not found'):
                reset_team(self.tmux, lead.id, None, 'Missing Pi')
        renamed = directory.rename(directory.with_name('renamed'))
        rejected = self.team_cli(lead.id, 'reset', 'Missing directory')
        self.assertIn('Saved team directory is not accessible', rejected.stderr)
        renamed.rename(directory)
        rejected = self.team_cli(workers[0], 'reset', 'Wrong caller')
        self.assertIn('original lead pane', rejected.stderr)
        self.assertEqual(self.tmux.run('list-panes', '-t', lead.window, '-F', fmt), before)
        self.tmux.run('respawn-pane', '-k', '-t', workers[1], sys.executable, '-c', 'import signal; signal.pause()')
        foreign = self.tmux.run('list-panes', '-t', lead.window, '-F', fmt)
        rejected = self.team_cli(lead.id, 'reset', 'Foreign pane')
        self.assertEqual((rejected.returncode, rejected.stdout), (1, ''))
        self.assertIn('teammate 2', rejected.stderr)
        self.assertEqual(self.tmux.run('list-panes', '-t', lead.window, '-F', fmt), foreign)
        self.tmux.run('break-pane', '-d', '-s', workers[1])
        untouched = self.tmux.run('display-message', '-p', '-t', workers[0], fmt)
        rejected = self.team_cli(lead.id, 'reset', 'Moved pane')
        self.assertEqual((rejected.returncode, rejected.stdout), (1, ''))
        self.assertIn('pane is missing, moved', rejected.stderr)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[0], fmt), untouched)
        self.tmux.run('kill-pane', '-t', workers[1])
        rejected = self.team_cli(lead.id, 'reset', 'Missing pane')
        self.assertEqual((rejected.returncode, rejected.stdout), (1, ''))
        self.assertIn('pane is missing, moved', rejected.stderr)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[0], fmt), untouched)

    def test_plain_reset_rechecks_lead_ownership_before_stopping_workers(self):
        from workmux import teams

        lead, workers, _, _, _ = self.resettable_team()
        eventually(lambda: team_status(self.tmux, lead.id, as_json=True) != 'null')
        fmt = '#{pane_id} #{pane_pid} #{pane_start_command} #{@workmux_team_registration} #{remain-on-exit}'
        before = [self.tmux.run('display-message', '-p', '-t', pane, fmt) for pane in workers]
        run_generation = teams._run_generation
        foreign = None

        def repurpose_after_preflight(tmux, window, ids, team, previous, panes, launches):
            nonlocal foreign
            tmux.run('respawn-pane', '-k', '-t', lead.id, sys.executable, '-c', 'import signal; signal.pause()')
            foreign = tmux.run('display-message', '-p', '-t', lead.id, fmt)
            return run_generation(tmux, window, ids, team, previous, panes, launches)

        with patch.object(teams, '_run_generation', side_effect=repurpose_after_preflight):
            with self.assertRaisesRegex(WorkmuxError, 'changed'):
                reset_team(self.tmux, lead.id, None, 'Lead changed')
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', lead.id, fmt), foreign)
        self.assertEqual([self.tmux.run('display-message', '-p', '-t', pane, fmt) for pane in workers], before)

    def test_plain_new_and_status_do_not_require_linux_process_replacement(self):
        session, caller, _ = self.session()
        executable = self.fake_team_pi(register_lead=True)
        with (patch('workmux.teams.shutil.which', return_value=str(executable)),
              patch('workmux.teams._require_linux', side_effect=AssertionError('plain new must stay portable')),
              patch('workmux.teams._resolve_launch', side_effect=AssertionError('plain new must not read profiles')),
              patch('workmux.teams.process_details', return_value=None),
              patch('workmux.teams.process_stat', return_value=None)):
            handle = new_team(self.tmux, caller.id, 'Portable startup')
            self.assertEqual(handle.lead_pid, int(self.tmux.run('display-message', '-p', '-t', handle.lead_pane_id,
                                                               '#{pane_pid}')))
            self.assertEqual(team_status(self.tmux, handle.lead_pane_id, as_json=True), 'null')
        self.assertEqual(self.tmux.pane(session + ':').id, caller.id)

    def test_plain_reset_failure_does_not_edit_a_worker_moved_during_startup(self):
        from workmux import teams

        lead, workers, _, _, _ = self.resettable_team()
        eventually(lambda: team_status(self.tmux, lead.id, as_json=True) != 'null')
        moved = None
        fmt = '#{window_id} #{@workmux_team_owner} #{@workmux_team_expected_launch} #{remain-on-exit}'

        def move_during_startup(*args):
            nonlocal moved
            self.tmux.run('break-pane', '-d', '-s', workers[0])
            moved = self.tmux.run('display-message', '-p', '-t', workers[0], fmt)
            raise WorkmuxError('test moved worker during startup')

        with patch.object(teams, '_registrations', side_effect=move_during_startup):
            with self.assertRaisesRegex(WorkmuxError, 'test moved worker'):
                reset_team(self.tmux, lead.id, None, 'Moved during startup')
        self.assertIsNotNone(moved)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[0], fmt), moved)
        self.assertNotEqual(self.tmux.pane(workers[0]).window, lead.window)
        self.assertTrue(self.tmux.run('show-options', '-pqv', '-t', workers[0], '@workmux_team_expected_launch'))
        self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', workers[1], '@workmux_team_expected_launch'), '')
        self.assertEqual(team_status(self.tmux, lead.id, as_json=True), 'null')

    def test_managed_reset_preserves_layout_focus_and_lead_after_reordering(self):
        master_args = ['--name', 'profile lead']
        master, terminal, workers, directory = self.managed_team(attach=True, master_args=master_args)
        root = Path(self.temporary.name)
        self.assertEqual(json.loads((root / 'master-args').read_text()), master_args)

        def launch_args(pane):
            token = self.tmux.run('show-options', '-pqv', '-t', pane, '@workmux_team_expected_launch')
            return json.loads((root / f'{token}.launch').read_text())

        self.assertEqual([launch_args(pane)[1] for pane in workers],
                         [['design', '--name', f'Initial phase-teammate{index}'] for index in (1, 2)])
        self.tmux.run('swap-window', '-d', '-s', master.window, '-t', master.session + ':0')
        self.tmux.run('move-window', '-d', '-s', master.window, '-t', master.session + ':9')
        self.tmux.run('select-window', '-t', master.session + ':' + master.window)
        original = json.loads(self.team_cli(master.id, 'status', '--json').stdout)
        leaders = [int(self.tmux.run('display-message', '-p', '-t', pane, '#{pane_pid}')) for pane in workers]
        master_pid = int((root / 'master-pi').read_text())
        self.assertEqual(set(original), {'teammate 1', 'teammate 2'})
        self.tmux.run('resize-pane', '-Z', '-t', master.id)
        fmt = '#{window_layout} #{window_visible_layout} #{window_zoomed_flag} #{pane_active} #{pane_pid}'
        before = self.tmux.run('display-message', '-p', '-t', master.id, fmt)
        worker_args = ['-n', 'both workers', '', ';']
        command = shlex.join(('workmux', 'team', 'reset', '--profile', ';', 'Override phase', '--', *worker_args))
        os.write(terminal, (command + '\r').encode())
        result = root / 'master-result'
        eventually(lambda: result.exists() and result.read_text())
        code, stdout, stderr = json.loads(result.read_text())
        self.assertEqual((code, stderr), (0, ''))
        new = json.loads(stdout)
        self.assertEqual(new, json.loads(self.team_cli(master.id, 'status', '--json').stdout))
        self.assertTrue(set(original.values()).isdisjoint(new.values()))
        for original_pid in [*original.values(), *leaders]:
            try:
                fd = os.pidfd_open(original_pid)
            except ProcessLookupError:
                continue
            try:
                self.assertEqual(select.select([fd], [], [], 0)[0], [fd])  # Exited, even if not yet reaped.
            finally:
                os.close(fd)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', master.id, fmt), before)
        os.kill(master_pid, 0)
        records = [launch_args(worker) for worker in workers]
        self.assertEqual([record[:3] for record in records],
                         [[role, [';', *worker_args], str(directory)] for role in ('teammate 1', 'teammate 2')])
        self.assertTrue(all(record[3] not in new.values() for record in records))

    @unittest.skipUnless(sys.platform == 'linux' and hasattr(os, 'pidfd_open'), 'managed teams require Linux pidfds')
    def test_managed_setup_failure_removes_reserved_panes_and_leaves_caller_intact(self):
        from workmux import teams

        session, caller, _ = self.session()
        root = Path(self.temporary.name)
        config = root / '.workmux' / 'config.toml'
        config.parent.mkdir()
        config.write_text('[team.profiles.lead]\ncommand = "exit 0"\n')
        fmt = '#{pane_id} #{pane_pid} #{window_layout}'
        before = self.tmux.run('list-panes', '-t', caller.window, '-F', fmt)
        start = teams._checked

        def fail_master_launch(tmux, target, guard, action):
            if action.startswith('"respawn-pane"'):
                self.assertEqual(len(tmux.panes(tmux.pane(target).window)), 4)
                raise WorkmuxError('test master launch failure')
            return start(tmux, target, guard, action)

        with (patch('workmux.teams.os.getcwd', return_value=str(root)),
              patch.object(teams, '_checked', side_effect=fail_master_launch)):
            with self.assertRaisesRegex(WorkmuxError, 'test master launch failure'):
                new_team(self.tmux, caller.id, 'Managed task', profile='lead')
        self.assertEqual(self.tmux.run('list-windows', '-t', session, '-F', '#{window_id}'), caller.window)
        self.assertEqual(self.tmux.run('list-panes', '-t', caller.window, '-F', fmt), before)
        self.assertEqual(self.tmux.pane(session + ':').id, caller.id)

    def test_managed_worker_exit_keeps_slot_and_closing_window_ends_team(self):
        master, _, workers, _ = self.managed_team()
        pair = json.loads(team_status(self.tmux, master.id, as_json=True))
        leader = int(self.tmux.run('display-message', '-p', '-t', workers[1], '#{pane_pid}'))
        exiting = os.pidfd_open(pair['teammate 1'])
        live = os.pidfd_open(pair['teammate 2'])
        live_leader = os.pidfd_open(leader)
        try:
            signal.pidfd_send_signal(exiting, signal.SIGTERM)
            eventually(lambda: self.tmux.run('display-message', '-p', '-t', workers[0], '#{pane_dead}') == '1')
            self.assertIsNone(json.loads(team_status(self.tmux, master.id, as_json=True)))
            self.tmux.run('send-keys', '-t', master.id, 'C-d')
            eventually(lambda: self.tmux.run('display-message', '-p', '-t', master.id, '#{pane_dead}') == '1')
            self.assertIn(f'lead\t{master.id} (exited', team_status(self.tmux, master.id))
            self.assertEqual(select.select([live], [], [], 0)[0], [])
            self.tmux.run('kill-window', '-t', master.window)
            for fd in (live, live_leader):
                self.assertEqual(select.select([fd], [], [], 5)[0], [fd])
            self.assertEqual(len(self.tmux.run('list-windows', '-t', master.session).splitlines()), 1)
        finally:
            for fd in (exiting, live, live_leader):
                os.close(fd)

    def test_managed_partial_startup_closes_registration_and_allows_retry(self):
        master, _, workers, _ = self.managed_team()
        fmt = '#{pane_id} #{pane_active} #{window_layout}'
        before = self.tmux.run('list-panes', '-t', master.window, '-F', fmt)
        original = json.loads(self.team_cli(master.id, 'status', '--json').stdout)
        partial = self.team_cli(master.id, 'reset', '--profile', 'partial', 'Partial phase')
        self.assertEqual((partial.returncode, partial.stdout), (1, ''))
        self.assertRegex(partial.stderr, r'teammate 2 .*profile command exited with status 23')
        self.assertEqual(self.team_cli(master.id, 'status', '--json').stdout, 'null\n')
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[1], '#{pane_dead}'), '1')
        for pane in workers:
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, '@workmux_team_expected_launch'), '')
        retry = self.team_cli(master.id, 'reset', '--profile', 'implementation', 'Implement')
        self.assertEqual((retry.returncode, retry.stderr), (0, ''))
        self.assertEqual(json.loads(retry.stdout), json.loads(self.team_cli(master.id, 'status', '--json').stdout))
        self.assertTrue(set(original.values()).isdisjoint(json.loads(retry.stdout).values()))
        self.assertEqual(self.tmux.run('list-panes', '-t', master.window, '-F', fmt), before)

    def test_managed_startup_timeout_closes_pending_slots(self):
        master, _, workers, _ = self.managed_team()
        with patch('workmux.teams._START_TIMEOUT', 0.5):
            with self.assertRaisesRegex(WorkmuxError,
                                        r'teammate 1 .*no live Pi registration; teammate 2 .*no live Pi registration'):
                reset_team(self.tmux, master.id, 'unregistered', 'Registration timeout')
        self.assertEqual(team_status(self.tmux, master.id, as_json=True), 'null')
        for pane in workers:
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, '@workmux_team_expected_launch'), '')

    def test_managed_retry_does_not_forget_registered_process_still_exiting(self):
        master, _, _, _ = self.managed_team(initial='stubborn')
        pid = json.loads(team_status(self.tmux, master.id, as_json=True))['teammate 1']
        root = Path(self.temporary.name)
        fd = os.pidfd_open(pid)
        try:
            with patch('workmux.teams._STOP_TIMEOUT', 0.5):
                for profile in ('first-attempt', 'retry'):
                    with self.assertRaisesRegex(WorkmuxError, 'Worker teardown did not complete'):
                        reset_team(self.tmux, master.id, profile, 'Retry phase')
                    self.assertEqual(team_status(self.tmux, master.id, as_json=True), 'null')
                    self.assertEqual(len(list(root.glob('*.launch'))), 2)
                    self.assertEqual(select.select([fd], [], [], 0)[0], [])
        finally:
            if not select.select([fd], [], [], 0)[0]:
                signal.pidfd_send_signal(fd, signal.SIGTERM)
            os.close(fd)
        result = self.team_cli(master.id, 'reset', '--profile', 'implementation', 'Implement')
        self.assertEqual((result.returncode, result.stderr), (0, ''))

    def test_managed_reset_is_serialized_and_ignores_stale_registration(self):
        master, _, workers, _ = self.managed_team()
        root = Path(self.temporary.name)
        old = self.tmux.run('show-options', '-pqv', '-t', workers[0], '@workmux_team_expected_launch')
        for pane in workers:
            self.tmux.run('set-option', '-p', '-t', pane, '@workmux_team_context', 'stale utilization')
        reset = self.team_cli(master.id, 'reset', '--profile', 'slow', 'Slow phase', asynchronous=True)
        try:
            def launched():
                for index, worker in enumerate(workers, 1):
                    launch = self.tmux.run('show-options', '-pqv', '-t', worker, '@workmux_team_expected_launch')
                    if not launch or not (root / f'{launch}.launch').exists():
                        return False
                    if json.loads((root / f'{launch}.launch').read_text())[1] != [
                        'slow', '--name', f'Slow phase-teammate{index}',
                    ]:
                        return False
                return True

            eventually(launched)
            for pane in workers:
                self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, '@workmux_team_context'), '')
            self.assertEqual(self.team_cli(master.id, 'status', '--json').stdout, 'null\n')
            blocked = self.team_cli(master.id, 'reset', '--profile', 'other', 'Blocked phase')
            self.assertEqual((blocked.returncode, blocked.stdout), (1, ''))
            self.assertIn('Another managed team operation', blocked.stderr)
            stale_guard = '#{==:#{@workmux_team_expected_launch},' + old + '}'
            self.tmux.run('if-shell', '-F', '-t', workers[0], stale_guard,
                          f'set-option -p -t {workers[0]} @workmux_team_registration {old}:{os.getpid()}')
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', workers[0], '@workmux_team_registration'), '')
            (root / 'allow-registration').touch()
            stdout, stderr = reset.communicate(timeout=8)
            self.assertEqual((reset.returncode, stderr), (0, ''))
            self.assertEqual(json.loads(stdout), json.loads(self.team_cli(master.id, 'status', '--json').stdout))
        finally:
            if reset.poll() is None:
                reset.kill()
                reset.communicate()

    def test_managed_reset_recovers_after_first_park_is_interrupted(self):
        master, _, workers, _ = self.managed_team()
        committed = json.loads(self.team_cli(master.id, 'status', '--json').stdout)
        code = '''
import os, signal, sys
from workmux import teams
from workmux.core import Tmux
respawn = teams._respawn
def interrupt_after_park(*args, **kwargs):
    respawn(*args, **kwargs)
    os.kill(os.getpid(), signal.SIGKILL)
teams._respawn = interrupt_after_park
teams.reset_team(Tmux(socket=sys.argv[1]), sys.argv[2], 'never-started', 'Interrupted phase')
'''
        result = subprocess.run([sys.executable, '-c', code, self.socket, master.id],
                                capture_output=True, text=True, timeout=8)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (-signal.SIGKILL, '', ''))
        eventually(lambda: self.tmux.run('display-message', '-p', '-t', workers[0], '#{pane_dead}') == '1')
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[1], '#{pane_dead}'), '0')
        self.assertEqual(self.team_cli(master.id, 'status', '--json').stdout, 'null\n')
        retry = self.team_cli(master.id, 'reset', '--profile', 'implementation', 'Recover phase')
        self.assertEqual((retry.returncode, retry.stderr), (0, ''))
        self.assertTrue(set(committed.values()).isdisjoint(json.loads(retry.stdout).values()))

    def test_managed_reset_preflights_lead_profile_directory_and_membership(self):
        master, _, workers, directory = self.managed_team()
        fmt = '#{pane_id} #{pane_pid}'
        before = self.tmux.run('list-panes', '-t', master.window, '-F', fmt)
        rejected = self.team_cli(workers[0], 'reset', '--profile', 'implementation', 'Implement')
        self.assertIn('original lead pane', rejected.stderr)
        rejected = self.team_cli(master.id, 'reset', '--profile', 'not-defined', 'Unknown profile')
        self.assertIn("No team profile 'not-defined'", rejected.stderr)
        renamed = directory.rename(directory.with_name('renamed'))
        rejected = self.team_cli(master.id, 'reset', '--profile', 'implementation', 'Implement')
        self.assertIn('Saved team directory is not accessible', rejected.stderr)
        renamed.rename(directory)
        self.assertEqual(self.tmux.run('list-panes', '-t', master.window, '-F', fmt), before)
        other = self.tmux.run('display-message', '-p', '-t', workers[0], '#{pane_pid}')
        self.tmux.run('break-pane', '-d', '-s', workers[1])
        rejected = self.team_cli(master.id, 'reset', '--profile', 'implementation', 'Implement')
        self.assertEqual((rejected.returncode, rejected.stdout), (1, ''))
        self.assertIn('pane is missing, moved', rejected.stderr)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[0], '#{pane_pid}'), other)
        self.assertEqual(self.team_cli(master.id, 'status', '--json').stdout, 'null\n')

    def test_managed_reset_refuses_manually_repurposed_lead(self):
        master, _, _, _ = self.managed_team()
        self.tmux.run('respawn-pane', '-k', '-t', master.id, sys.executable, '-c', 'import signal; signal.pause()')
        fmt = '#{pane_id} #{pane_pid} #{pane_dead} #{pane_start_command} #{@workmux_team_registration}'
        before = self.tmux.run('list-panes', '-t', master.window, '-F', fmt)
        rejected = self.team_cli(master.id, 'reset', '--profile', 'implementation', 'Implement')
        self.assertEqual((rejected.returncode, rejected.stdout), (1, ''))
        self.assertIn('Original lead pane: pane was not started by this team', rejected.stderr)
        self.assertEqual(self.tmux.run('list-panes', '-t', master.window, '-F', fmt), before)

    def test_managed_reset_refuses_manually_repurposed_pane(self):
        master, _, workers, _ = self.managed_team()
        fmt = '#{pane_pid} #{pane_dead} #{pane_start_command}'
        untouched = self.tmux.run('display-message', '-p', '-t', workers[0], fmt)
        self.tmux.run('respawn-pane', '-k', '-t', workers[1], sys.executable, '-c', 'import signal; signal.pause()')
        foreign = self.tmux.run('display-message', '-p', '-t', workers[1], fmt)
        self.assertEqual(self.team_cli(master.id, 'status', '--json').stdout, 'null\n')
        rejected = self.team_cli(master.id, 'reset', '--profile', 'implementation', 'Implement')
        self.assertEqual((rejected.returncode, rejected.stdout), (1, ''))
        self.assertIn('teammate 2', rejected.stderr)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[1], fmt), foreign)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[0], fmt), untouched)
        self.tmux.run('respawn-pane', '-k', '-t', workers[1], sys.executable, '-c', 'pass')
        eventually(lambda: self.tmux.run('display-message', '-p', '-t', workers[1], '#{pane_dead}') == '1')
        self.assertEqual(self.team_cli(master.id, 'reset', '--profile', 'design', 'Review').returncode, 1)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[0], fmt), untouched)

    def test_managed_tmux_guard_refuses_repurpose_after_preflight(self):
        from workmux import teams

        master, _, workers, _ = self.managed_team()
        original_checked = teams._checked
        foreign = None
        fmt = '#{pane_pid} #{pane_start_command}'

        def replace_before_park(tmux, target, guard, action):
            nonlocal foreign
            if target == workers[1] and action.startswith('"respawn-pane"'):
                tmux.run('respawn-pane', '-k', '-t', target, sys.executable, '-c', 'import signal; signal.pause()')
                foreign = tmux.run('display-message', '-p', '-t', target, fmt)
            return original_checked(tmux, target, guard, action)

        with patch.object(teams, '_checked', side_effect=replace_before_park):
            with self.assertRaisesRegex(WorkmuxError, 'changed during the operation'):
                reset_team(self.tmux, master.id, 'implementation', 'Implement')
        self.assertIsNotNone(foreign)
        self.assertEqual(self.tmux.run('display-message', '-p', '-t', workers[1], fmt), foreign)
        self.assertEqual(team_status(self.tmux, master.id, as_json=True), 'null')

    def test_managed_clear_keeps_processes_and_edited_options(self):
        master, _, workers, _ = self.managed_team()
        metadata = json.loads(self.tmux.run('show-options', '-wqv', '-t', master.window, '@workmux-team'))
        metadata['name'] = 'Old Team'
        for pane in (master.id, *workers):
            self.tmux.run('set-option', '-p', '-t', pane, '@workmux_team_context', 'stale utilization')
        self.tmux.run('set-option', '-w', '-t', master.window, '@workmux-team', json.dumps(metadata), ';',
                      'set-option', '-w', '-t', master.window, '@workmux-team-name', 'edited', ';',
                      'set-option', '-w', '-t', master.window, '@workmux-team-role', 'edited', ';',
                      'set-option', '-p', '-t', workers[1], 'remain-on-exit', 'off')
        before = self.tmux.run('list-panes', '-t', master.window, '-F', '#{pane_id} #{pane_pid}')
        result = self.team_cli(master.id, 'clear')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))
        self.assertEqual(self.tmux.run('list-panes', '-t', master.window, '-F', '#{pane_id} #{pane_pid}'), before)
        self.assertEqual(self.tmux.run('show-options', '-wqv', '-t', master.window, '@workmux-team-role'), 'edited')
        self.assertEqual(self.tmux.run('show-options', '-wqv', '-t', master.window, '@workmux-team-name'), 'edited')
        self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', workers[1], 'remain-on-exit'), 'off')
        self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', workers[1], '@workmux_team_expected_launch'), '')
        for pane in (master.id, *workers):
            self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', pane, '@workmux_team_context'), '')
        with self.assertRaisesRegex(WorkmuxError, 'no team'):
            team_status(self.tmux, master.id)

    def attach(self, session, output=None):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        environment = dict(os.environ, TERM="xterm-256color")
        environment.pop("TMUX", None)
        environment.pop("TMUX_PANE", None)
        client = subprocess.Popen(
            ["tmux", "-S", self.socket, "-f", os.devnull, "attach-session", "-t", session],
            stdin=slave, stdout=slave, stderr=slave, env=environment,
        )
        os.close(slave)
        self.clients.append(client)
        self.master_fds.append(master)

        def drain():
            while not self.stop_readers.is_set():
                try:
                    readable, _, _ = select.select([master], [], [], 0.1)
                    if readable:
                        data = os.read(master, 65536)
                        if not data:
                            break
                        if output is not None:
                            output.extend(data)
                except OSError:
                    break

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        self.reader_threads.append(reader)

        def attached_client():
            # Registration precedes attachment. Match this process and wait for its
            # requested session instead of accepting any client on the server.
            clients = self.tmux.run(
                "list-clients", "-F", "#{client_pid}\t#{client_name}\t#{session_id}",
            )
            for line in clients.splitlines():
                pid, name, attached_session = line.split("\t")
                if pid == str(client.pid) and attached_session == session:
                    return name
            return None

        client_name = eventually(attached_client, "client did not attach to the requested session")
        return master, client, client_name

    def client_session(self, client):
        # display-message -c chooses where to display a message, not the pane
        # context used for #{session_id}. Query the actual client's session.
        clients = self.tmux.run("list-clients", "-F", "#{client_name}\t#{session_id}")
        return dict(line.split("\t") for line in clients.splitlines()).get(client)

    def native_session(self, name="native", *command):
        pane = self.tmux.run("new-session", "-d", "-s", name, "-x", "120", "-y", "40",
                             "-P", "-F", "#{pane_id}", *command)
        return self.tmux.pane(pane).session, pane

    @unittest.skipUnless(shutil.which("workmux") and find_spec("readline"), "workmux with readline is required")
    def test_session_popup_completes_directories_and_switches_its_client(self):
        self.check_session_popup(reuse=False)

    @unittest.skipUnless(shutil.which("workmux") and find_spec("readline"), "workmux with readline is required")
    def test_session_popup_switches_to_existing_session_without_resetting_it(self):
        self.check_session_popup(reuse=True)

    def check_session_popup(self, *, reuse):
        cwd = Path(self.temporary.name) / 'pane with spaces; $literal'
        cwd.mkdir()
        project = cwd / 'owner' / 'Project With Spaces'
        project.mkdir(parents=True)
        name = 'owner/Project With Spaces'
        (project.parent / 'Project-file').touch()
        with patch.dict(os.environ, INPUTRC=os.devnull, EDITRC=os.devnull):
            native = self.tmux.run('new-session', '-d', '-s', 'native', '-c', str(cwd),
                                   '-P', '-F', '#{session_id}', 'sleep 60')
        self.tmux.run('source-file', '-', input=(
            'set -s command-alias[100] \'wn=display-popup -EE -T "New session" '
            '-d "#{pane_current_path}" workmux session new --interactive\'\n'
        ))
        self.tmux.run('set-option', '-g', 'prefix', 'C-b')
        self.tmux.run('bind-key', ':', 'command-prompt', '-p', 'Test command:')
        existing = None
        if reuse:
            existing = self.tmux.new_session(name, str(project))
            active = self.tmux.new_window(self.tmux.pane(existing + ':').id, 'keep this window')
        output = bytearray()
        master, _, client = self.attach(native, output)
        other_session, _ = self.native_session('other', 'sleep 60')
        _, _, other_client = self.attach(other_session)
        os.write(master, b'\x02:')
        eventually(lambda: b'Test command:' in output)
        os.write(master, b'wn\r')
        eventually(lambda: b'Directory: .' in output, 'prefilled directory prompt did not appear')
        os.write(master, b'/owner/Proj\t\r')
        if reuse:
            eventually(lambda: b'Name: owner/Project With Spaces' in output, 'prefilled name prompt did not appear')
            os.write(master, b'\r')
        session = eventually(lambda: next((s for s in self.tmux.sessions() if s.name == name), None))
        self.assertEqual(session.directory, str(project))
        eventually(lambda: self.client_session(client) == session.id, 'popup client did not switch sessions')
        self.assertEqual(self.client_session(other_client), other_session)
        if existing is not None:
            self.assertEqual(session.id, existing)
            self.assertEqual(self.tmux.pane(existing + ':').id, active)
            self.assertEqual(self.tmux.sessions(), [session])
        else:
            self.assertNotIn(b'Name: ', output)

    def test_attach_identifies_each_client_and_waits_for_its_session(self):
        first, _ = self.native_session("first")
        second, _ = self.native_session("second")
        _, first_process, first_client = self.attach(first)
        _, second_process, second_client = self.attach(second)
        self.assertNotEqual(first_client, second_client)
        for client, session in ((first_client, first), (second_client, second)):
            self.assertEqual(self.client_session(client), session)
        self.assertNotEqual(first_process.pid, second_process.pid)

    def test_last_shell_exit_closes_enabled_session_and_attached_client(self):
        session, pane = self.native_session()
        other, _ = self.native_session("other")
        self.tmux.enable(pane)
        _, client, _ = self.attach(session)
        self.tmux.run("send-keys", "-t", pane, "exit", "Enter")
        eventually(lambda: not self.tmux.sessions())
        client.wait(timeout=3)
        self.assertEqual(self.tmux.run("list-sessions", "-F", "#{session_id}"), other)

    def test_last_shell_exit_closes_detached_session(self):
        _, content, _ = self.session()
        # Keep the server alive so discovery cannot race its final-session shutdown.
        other, _ = self.native_session("other")
        self.tmux.run("send-keys", "-t", content.id, "exit", "Enter")
        eventually(lambda: not self.tmux.sessions())
        self.assertEqual(self.tmux.run("list-sessions", "-F", "#{session_id}"), other)

    def test_last_content_exit_closes_only_its_window(self):
        session, content, _ = self.session()
        other = self.tmux.new_window(content.id, "other")
        other_window = self.tmux.pane(other).window
        self.tmux.run("select-window", "-t", content.window)
        self.tmux.run("send-keys", "-t", content.id, "exit", "Enter")
        eventually(lambda: self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}") == other_window)
        self.assertEqual(self.tmux.pane(session + ":").id, other)
        self.assertEqual(len(self.tmux.panes(other_window)), 2)
        self.assertEqual(sum(item.sidebar for item in self.tmux.panes(other_window)), 1)

    def test_last_content_exit_honors_renumber_windows(self):
        session, content, _ = self.session()
        self.tmux.run("set-option", "-t", session, "base-index", "1", ";",
                      "set-option", "-t", session, "renumber-windows", "on", ";",
                      "move-window", "-r", "-t", session + ":")
        closing = self.tmux.new_window(content.id, "closing")
        kept = self.tmux.new_window(closing, "kept")
        kept_window = self.tmux.pane(kept).window
        target = session + ":" + kept_window
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", target, "#{window_index}"), "3")

        self.tmux.run("send-keys", "-t", closing, "exit", "Enter")
        eventually(lambda: self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}")
                   == f"{content.window}\n{kept_window}")
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", target, "#{window_index}"), "2")

    def test_last_content_exit_closes_shared_window_in_all_sessions(self):
        session, content, _ = self.session()
        closing = self.tmux.new_window(content.id, "closing")
        shared = self.tmux.pane(closing).window
        other, other_pane = self.native_session("other")
        other_window = self.tmux.pane(other_pane).window
        self.tmux.run("link-window", "-d", "-s", session + ":" + shared, "-t", other + ":")
        self.assertIn(shared, self.tmux.run("list-windows", "-t", other, "-F", "#{window_id}").splitlines())

        self.tmux.run("send-keys", "-t", closing, "exit", "Enter")
        eventually(lambda: self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}") == content.window)
        self.assertEqual(self.tmux.run("list-windows", "-t", other, "-F", "#{window_id}"), other_window)
        self.assertEqual(self.tmux.pane(other_pane).session, other)

    def test_background_window_closes_without_changing_current_window(self):
        session, content, _ = self.session()
        current = self.tmux.new_window(content.id, "current")
        current_window = self.tmux.pane(current).window
        self.tmux.run("kill-pane", "-t", content.id)
        eventually(lambda: self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}") == current_window)
        self.assertEqual(self.tmux.pane(session + ":").id, current)
        self.assertEqual(len(self.tmux.panes(current_window)), 2)

    def test_killing_final_content_pane_removes_only_its_session(self):
        first, content, _ = self.session("first")
        second, other, _ = self.session("second")
        self.tmux.run("kill-pane", "-t", content.id)
        eventually(lambda: [session.id for session in self.tmux.sessions()] == [second])
        self.assertEqual(self.tmux.pane(other.id).session, second)
        self.assertNotIn(first, self.tmux.run("list-sessions", "-F", "#{session_id}").splitlines())

    def test_only_final_content_pane_closes_window(self):
        session, content, sidebar = self.session()
        other = self.tmux.split(content.id, "right")
        self.tmux.run("kill-pane", "-t", content.id)
        eventually(lambda: len(self.tmux.panes(content.window)) == 2)
        # Exercise the cleanup guard even if its caller had a stale empty snapshot.
        self.tmux.close_empty_window(sidebar)
        self.assertEqual(self.tmux.pane(other).session, session)
        self.assertTrue(self.tmux.pane(sidebar.id).sidebar)
        native, _ = self.native_session("other")
        self.tmux.run("kill-pane", "-t", other)
        eventually(lambda: not self.tmux.sessions())
        self.assertEqual(self.tmux.run("list-sessions", "-F", "#{session_id}"), native)

    def test_closing_final_window_preserves_other_sessions(self):
        _, content, _ = self.session("first")
        second, other, _ = self.session("second")
        self.tmux.run("kill-window", "-t", content.window)
        eventually(lambda: [session.id for session in self.tmux.sessions()] == [second])
        self.assertEqual(self.tmux.pane(other.id).session, second)

    def test_session_end_honors_detach_on_destroy_and_preserves_native_session(self):
        session, pane = self.native_session("managed")
        other, other_pane = self.native_session("other")
        self.tmux.run("set-option", "-g", "detach-on-destroy", "off")
        self.tmux.enable(pane)
        _, client, client_name = self.attach(session)
        self.tmux.run("send-keys", "-t", pane, "exit", "Enter")
        eventually(lambda: not self.tmux.sessions())
        eventually(lambda: self.client_session(client_name) == other)
        self.assertIsNone(client.poll())
        self.assertEqual(self.tmux.run("show-options", "-gv", "detach-on-destroy"), "off")
        self.assertEqual(self.tmux.pane(other_pane).session, other)
        self.assertEqual(len(self.tmux.panes(self.tmux.pane(other_pane).window)), 1)

    def test_remain_on_exit_retains_dead_content_pane_and_session(self):
        session, content, sidebar = self.session()
        self.tmux.run("set-option", "-w", "-t", content.window, "remain-on-exit", "on")
        self.tmux.run("send-keys", "-t", content.id, "exit", "Enter")
        eventually(lambda: self.tmux.run("display-message", "-p", "-t", content.id, "#{pane_dead}") == "1")
        self.tmux.close_empty_window(sidebar)
        self.assertEqual(self.tmux.pane(content.id).session, session)
        self.assertEqual(len(self.tmux.panes(content.window)), 2)
        self.assertEqual(self.tmux.run("show-options", "-wv", "-t", content.window, "remain-on-exit"), "on")

    def test_cleanup_never_closes_unowned_or_content_only_window(self):
        session, pane = self.native_session()
        self.tmux.close_empty_window(self.tmux.pane(pane))
        self.assertEqual(self.tmux.pane(pane).session, session)
        # Neither ownership marker alone is enough to authorize destruction.
        self.tmux.run("set-option", "-p", "-t", pane, "@workmux-sidebar", "1")
        self.tmux.close_empty_window(self.tmux.pane(pane))
        self.assertEqual(self.tmux.pane(pane).session, session)
        self.tmux.run("set-option", "-pu", "-t", pane, "@workmux-sidebar")
        self.tmux.run("set-option", "-t", session, "@workmux", "1")
        self.tmux.close_empty_window(self.tmux.pane(pane))
        self.assertEqual(self.tmux.pane(pane).session, session)

    def test_new_window_from_focused_sidebar_preserves_live_content(self):
        session, content, sidebar = self.session()
        self.tmux.toggle_sidebar(content.id)
        self.tmux.new_window(sidebar.id, "next")
        self.assertEqual(len(self.tmux.panes(content.window)), 2)
        self.assertFalse(self.tmux.pane(content.id).sidebar)
        self.assertEqual(len(self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}").splitlines()), 2)

    def test_reenable_recovers_missing_directory_metadata(self):
        session, pane = self.native_session()
        self.tmux.enable(pane)
        self.tmux.run("set-option", "-u", "-t", session, "@workmux-dir")
        result = self.tmux.enable(pane)
        self.assertEqual(result.sidebars_added, 0)
        self.assertEqual(self.tmux.run("show-options", "-qv", "-t", session, "@workmux-dir"),
                         self.tmux.pane(pane).directory)

    def test_stock_bindings_enable_without_warnings_and_keep_menus_unchanged(self):
        _, pane = self.native_session()
        menus = {key: self.tmux.run("list-keys", "-T", "prefix", key) for key in ("<", ">")}
        result = self.tmux.enable(pane)
        self.assertEqual(result.warnings, ())
        self.assertIn("dispatch", self.tmux.run("list-keys", "-T", "prefix", "E"))
        for key, original in menus.items():
            self.assertEqual(self.tmux.run("list-keys", "-T", "prefix", key), original)
        self.assertEqual(self.tmux.enable(pane).warnings, ())

    def test_native_balance_key_equalizes_content_without_resizing_sidebar(self):
        session, pane = self.native_session()
        self.tmux.enable(pane)
        self.tmux.split(pane, "right")
        self.tmux.run("select-pane", "-t", pane)
        master, _, _ = self.attach(session)
        self.tmux.run("resize-pane", "-t", pane, "-x", "20")
        os.write(master, b"\x02E")
        eventually(lambda: self.tmux.pane(pane).width == 41)
        window = self.tmux.pane(pane).window
        sidebar = next(item.id for item in self.tmux.panes(window) if item.sidebar)
        self.assert_sidebar_layout(window, sidebar, [item.id for item in self.tmux.panes(window)])
        self.assertTrue(self.tmux.pane(pane).active)

    def test_balancing_nested_content_preserves_topology_and_other_groups(self):
        _, content, sidebar = self.session()
        right = self.tmux.split(content.id, "right")
        bottom = self.tmux.split(right, "down")
        self.tmux.run("resize-pane", "-t", right, "-y", "10")
        self.tmux.run("set-option", "-w", "-t", content.window, "@workmux-layout", "main-vertical")
        before_left = self.tmux.run("display-message", "-p", "-t", content.id,
                                    "#{pane_left} #{pane_top} #{pane_width} #{pane_height}")
        self.tmux.balance(right)
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", right, "#{pane_height}"), "20")
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", bottom, "#{pane_height}"), "19")
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", content.id,
                                      "#{pane_left} #{pane_top} #{pane_width} #{pane_height}"), before_left)
        self.assertTrue(self.tmux.pane(bottom).active)
        self.assertEqual(self.tmux.run("show-options", "-wqv", "-t", content.window, "@workmux-layout"),
                         "main-vertical")
        first = self.tmux.run("display-message", "-p", "-t", content.window, "#{window_layout}")
        self.tmux.balance(right)
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", content.window, "#{window_layout}"), first)
        self.assert_sidebar_layout(content.window, sidebar.id, [content.id, sidebar.id, right, bottom])

    def test_balance_from_sidebar_uses_content_and_preserves_sidebar_focus(self):
        _, content, sidebar = self.session()
        self.tmux.split(content.id, "right")
        self.tmux.run("resize-pane", "-t", content.id, "-x", "20")
        self.tmux.toggle_sidebar(content.id)
        self.tmux.run("resize-pane", "-Z", "-t", sidebar.id)
        self.tmux.balance(sidebar.id)
        self.assertTrue(self.tmux.pane(sidebar.id).active)
        self.assertFalse(self.tmux.pane(sidebar.id).zoomed)
        self.assertEqual(self.tmux.pane(sidebar.id).width, 36)
        self.assertEqual(self.tmux.pane(content.id).width, 41)

    def test_balancing_single_content_pane_does_not_spread_sidebar_and_content(self):
        _, content, sidebar = self.session()
        self.tmux.balance(content.id)
        self.tmux.balance(content.id)
        self.assertEqual(self.tmux.pane(sidebar.id).width, 36)
        self.assertEqual(self.tmux.pane(content.id).width, 83)

    def test_balancing_honors_top_and_bottom_pane_border_status(self):
        for status in ("top", "bottom"):
            session, pane = self.native_session(status)
            self.tmux.run("set-option", "-w", "-t", self.tmux.pane(pane).window, "pane-border-status", status)
            self.tmux.enable(pane)
            other = self.tmux.split(pane, "down")
            self.tmux.run("resize-pane", "-t", pane, "-y", "10")
            self.tmux.balance(pane)
            first_height = int(self.tmux.run("display-message", "-p", "-t", pane, "#{pane_height}"))
            second_height = int(self.tmux.run("display-message", "-p", "-t", other, "#{pane_height}"))
            self.assertLessEqual(abs(first_height - second_height), 1)
            sidebar = next(item for item in self.tmux.panes(self.tmux.pane(pane).window) if item.sidebar)
            self.assertEqual(sidebar.width, 36)

    def test_unsupported_scrollbar_balancing_does_not_modify_layout(self):
        _, content, _ = self.session()
        self.tmux.split(content.id, "right")
        try:
            self.tmux.run("set-option", "-w", "-t", content.window, "pane-scrollbars", "on")
        except WorkmuxError:
            self.skipTest("This tmux version does not support scrollbars")
        before = self.tmux.run("display-message", "-p", "-t", content.window, "#{window_layout}")
        with self.assertRaisesRegex(WorkmuxError, "scrollbars"):
            self.tmux.balance(content.id)
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", content.window, "#{window_layout}"), before)

    def test_native_enable_is_idempotent_and_preserves_user_preferences(self):
        session, pane = self.native_session()
        self.tmux.run("split-window", "-h", "-t", pane)
        self.tmux.run("new-window", "-t", session + ":", "-n", "second")
        before = self.tmux.run("list-panes", "-s", "-t", session, "-F", "#{pane_id}").splitlines()
        active = self.tmux.pane(session + ":").id
        self.tmux.run("set-option", "-g", "prefix", "C-a")
        self.tmux.run("set-option", "-g", "status-position", "bottom")
        self.tmux.run("set-option", "-g", "status-style", "bg=blue")
        self.tmux.run("bind-key", "X", "display-message", "user-action")
        unrelated = self.tmux.run("list-keys", "-T", "prefix", "X")
        first = self.tmux.enable(pane)
        bindings = self.tmux.run("list-keys")
        second = self.tmux.enable(pane)
        self.assertEqual(first.sidebars_added, 2)
        self.assertEqual(second.sidebars_added, 0)
        self.assertEqual(self.tmux.run("list-keys"), bindings)
        self.assertEqual(self.tmux.run("list-keys", "-T", "prefix", "X"), unrelated)
        self.assertEqual(self.tmux.run("show-options", "-gv", "prefix"), "C-a")
        self.assertEqual(self.tmux.run("show-options", "-gv", "status-position"), "bottom")
        self.assertEqual(self.tmux.run("show-options", "-gv", "status-style"), "bg=blue")
        self.assertEqual(self.tmux.pane(session + ":").id, active)
        after = self.tmux.run("list-panes", "-s", "-t", session, "-F", "#{pane_id}").splitlines()
        self.assertTrue(set(before).issubset(after))
        self.assertEqual(len(after), len(before) + 2)
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", session, "#{session_name}"), "native")

    def test_focus_hook_preserves_existing_hooks_and_reenable_is_idempotent(self):
        session, pane = self.native_session()
        window = self.tmux.pane(pane).window
        sidebar = self.tmux.run("split-window", "-d", "-h", "-t", pane,
                                "-P", "-F", "#{pane_id}", "sleep 600")
        self.tmux.run("set-option", "-p", "-t", sidebar, "@workmux-sidebar", "1")
        self.tmux.run("set-hook", "-p", "-t", pane, "pane-focus-in[1]", "display-message content-hook")
        content_hooks = self.tmux.run("show-hooks", "-p", "-t", pane, "pane-focus-in")
        scopes = [("-gw",), ("-w", "-t", window), ("-p", "-t", sidebar)]
        originals = []
        for index, scope in enumerate(scopes):
            self.tmux.run("set-hook", *scope, f"pane-focus-in[{10 + index}]",
                          f"set-option -s @user-focus-{index} preserved")
            originals.append(self.tmux.run("show-hooks", *scope, "pane-focus-in"))
        self.tmux.run("set-option", "-s", "focus-events", "on")
        self.tmux.enable(pane)
        snapshots = []
        for scope, original in zip(scopes, originals):
            current = self.tmux.run("show-hooks", *scope, "pane-focus-in")
            self.assertIn(original, current)
            self.assertEqual(current.count("select-pane -l"), 1)
            snapshots.append(current)
        self.tmux.enable(pane)
        self.tmux.new_session("another", self.temporary.name)
        for scope, snapshot in zip(scopes, snapshots):
            self.assertEqual(self.tmux.run("show-hooks", *scope, "pane-focus-in"), snapshot)
        self.assertEqual(self.tmux.run("show-options", "-sv", "focus-events"), "on")
        self.assertEqual(self.tmux.run("show-hooks", "-p", "-t", pane, "pane-focus-in"), content_hooks)
        self.attach(session)
        self.tmux.run("select-pane", "-t", sidebar)
        eventually(lambda: self.tmux.pane(pane).active)
        eventually(lambda: self.tmux.run("show-options", "-sqv", "@user-focus-2") == "preserved")

    def test_focus_hooks_extend_new_local_arrays_on_reenable(self):
        session, content, sidebar = self.session()
        self.tmux.run("set-hook", "-w", "-t", content.window, "pane-focus-in[7]",
                      "set-option -s @local-window-hook ran")
        self.tmux.run("set-hook", "-p", "-t", sidebar.id, "pane-focus-in[9]",
                      "set-option -s @local-pane-hook ran")
        self.tmux.enable(content.id)
        self.tmux.run("set-option", "-s", "focus-events", "on")
        self.attach(session)
        self.tmux.run("select-pane", "-t", sidebar.id)
        eventually(lambda: self.tmux.pane(content.id).active)
        eventually(lambda: self.tmux.run("show-options", "-sqv", "@local-pane-hook") == "ran")
        self.assertEqual(self.tmux.run("show-options", "-sqv", "@local-window-hook"), "ran")

    def test_focus_hook_does_not_shadow_new_global_hooks_or_replace_user_edits(self):
        session, pane = self.native_session()
        self.tmux.enable(pane)
        self.assertEqual(self.tmux.run("show-hooks", "-t", session, "pane-focus-in"), "")
        self.tmux.run("set-hook", "-g", "pane-focus-in[90]", "set-option -s @late-hook ran")
        self.tmux.run("set-option", "-s", "focus-events", "on")
        self.attach(session)
        eventually(lambda: self.tmux.run("show-options", "-sqv", "@late-hook") == "ran")
        owned = self.tmux.run("show-options", "-gwqv", FOCUS_HOOK_OPTION)
        for replacement in ("set-option -s @replacement preserved", None):
            if replacement is None:
                self.tmux.run("set-hook", "-gu", owned)
            else:
                self.tmux.run("set-hook", "-g", owned, replacement)
            before = self.tmux.run("show-hooks", "-g", "pane-focus-in")
            self.tmux.enable(pane)
            self.assertEqual(self.tmux.run("show-hooks", "-g", "pane-focus-in"), before)

    def test_focus_hook_registration_failure_rolls_back_hooks_and_activation(self):
        session, pane = self.native_session()
        self.tmux.run("set-hook", "-g", "pane-focus-in[90]", "display-message user-hook")
        window = self.tmux.pane(pane).window
        self.tmux.run("set-hook", "-w", "-t", window, "pane-focus-in[5]", "display-message local-hook")
        original = self.tmux.run("show-hooks", "-g", "pane-focus-in")
        local = self.tmux.run("show-hooks", "-w", "-t", window, "pane-focus-in")
        real_run = self.tmux.run

        def fail_marker(*args, **kwargs):
            if args[0] == "set-option" and FOCUS_HOOK_OPTION in args and "-w" in args and "-u" not in args:
                raise WorkmuxError("injected focus hook marker failure")
            return real_run(*args, **kwargs)

        with patch.object(self.tmux, "run", side_effect=fail_marker):
            with self.assertRaisesRegex(WorkmuxError, "injected focus hook marker"):
                self.tmux.enable(pane)
        self.assertEqual(self.tmux.run("show-hooks", "-g", "pane-focus-in"), original)
        self.assertEqual(self.tmux.run("show-hooks", "-w", "-t", window, "pane-focus-in"), local)
        self.assertEqual(self.tmux.run("show-options", "-gwqv", FOCUS_HOOK_OPTION), "")
        self.assertEqual(self.tmux.run("show-options", "-qv", "-t", session, "@workmux"), "")
        self.assertEqual(len(self.tmux.panes(self.tmux.pane(pane).window)), 1)
        self.tmux.enable(pane)  # Registration locks and ownership remain usable.

    def test_focus_hook_never_overwrites_a_concurrent_plugin_entry(self):
        _, pane = self.native_session()
        real_run = self.tmux.run
        inserted = None

        def concurrent_hook(*args, **kwargs):
            nonlocal inserted
            if args[:2] == ("set-option", "-o") and "-gw" in args:
                inserted = args[3]
                real_run("set-hook", "-g", inserted, "display-message concurrent-plugin")
            return real_run(*args, **kwargs)

        with patch.object(self.tmux, "run", side_effect=concurrent_hook):
            with self.assertRaisesRegex(WorkmuxError, "already set"):
                self.tmux.enable(pane)
        self.assertEqual(self.tmux.run("show-options", "-gqv", inserted),
                         "display-message concurrent-plugin")
        self.assertEqual(self.tmux.run("show-options", "-gwqv", FOCUS_HOOK_OPTION), "")
        self.tmux.enable(pane)

    def test_activation_keybinding_and_native_creation_layout_shortcuts(self):
        session, pane = self.native_session()
        self.tmux.run("set-option", "-g", "prefix", "C-a")
        self.tmux.run("set-option", "-g", "repeat-time", "0")
        command = self.tmux.helper("enable", "--pane", "#{pane_id}", "--client", "#{client_name}", portable=True)
        self.tmux.run("bind-key", "W", "run-shell", "-b", command)
        master, _, _ = self.attach(session)
        os.write(master, b"\x01W")
        eventually(lambda: self.tmux.run("show-options", "-t", session, "-qv", "@workmux-enabled") == "1")
        eventually(lambda: "dispatch" in self.tmux.run("list-keys", "-T", "prefix", "c"))
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", pane, "#{pane_in_mode}"), "0")
        os.write(master, b"\x01c")
        eventually(lambda: len(self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}").splitlines()) == 2)
        eventually(lambda: len(self.tmux.panes(self.tmux.pane(session + ":").window)) == 2)
        window = self.tmux.pane(session + ":").window
        os.write(master, b"\x01%")
        eventually(lambda: len(self.tmux.panes(window)) == 3)
        os.write(master, b'\x01"')
        eventually(lambda: len(self.tmux.panes(window)) == 4)
        os.write(master, b"\x01\x1b5")
        eventually(lambda: self.tmux.run("show-options", "-wqv", "-t", window, "@workmux-layout") == "tiled")
        sidebar = next(item.id for item in self.tmux.panes(window) if item.sidebar)
        self.assert_sidebar_layout(window, sidebar, [item.id for item in self.tmux.panes(window)])

    def test_adapted_bindings_preserve_native_behavior_in_disabled_session(self):
        enabled, pane = self.native_session("enabled")
        disabled, other = self.native_session("disabled")
        self.tmux.enable(pane)
        master, _, _ = self.attach(disabled)
        os.write(master, b"\x02c")
        eventually(lambda: len(self.tmux.run("list-windows", "-t", disabled, "-F", "#{window_id}").splitlines()) == 2)
        self.assertEqual(len(self.tmux.panes(self.tmux.pane(disabled + ":").window)), 1)
        os.write(master, b"\x02%")
        eventually(lambda: len(self.tmux.panes(self.tmux.pane(disabled + ":").window)) == 2)
        self.assertFalse(any(item.sidebar for item in self.tmux.panes(self.tmux.pane(disabled + ":").window)))
        self.assertEqual(self.tmux.run("show-options", "-qv", "-t", disabled, "@workmux"), "")

    def test_reload_then_reenable_adapts_new_binding_without_nesting(self):
        session, pane = self.native_session()
        self.tmux.run("source-file", "-", input='bind-key -r -T prefix v split-window -h -l 30\n')
        self.tmux.enable(pane)
        before_panes = self.tmux.run("list-panes", "-s", "-t", session, "-F", "#{pane_id}")
        self.tmux.run("source-file", "-", input=(
            'bind-key -r -N "new note" -T prefix v split-window -v -l 10\n'
            'set-option -g status-style bg=green\n'
        ))
        self.tmux.enable(pane)
        self.tmux.enable(pane)
        adapted = self.tmux.run("list-keys", "-T", "prefix", "v")
        self.assertEqual(adapted.count("@workmux-enabled"), 1)
        state = json.loads(self.tmux.run("show-options", "-sqv", "@workmux-binding-state"))
        self.assertTrue(all("@workmux-enabled" not in entry["original"] for entry in state["bindings"].values()))
        self.assertIn("new note", self.tmux.run("list-keys", "-N", "-T", "prefix", "v"))
        self.assertIn("split-window -v -l 10", adapted)
        self.assertEqual(self.tmux.run("show-options", "-gv", "status-style"), "bg=green")
        self.assertEqual(self.tmux.run("list-panes", "-s", "-t", session, "-F", "#{pane_id}"), before_panes)
        master, _, _ = self.attach(session)
        os.write(master, b"\x02v")
        eventually(lambda: len(self.tmux.panes(self.tmux.pane(pane).window)) == 3)
        created = self.tmux.pane(session + ":")
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", created.id, "#{pane_height}"), "10")

    def test_reenable_adds_missing_sidebars_without_touching_existing_ones(self):
        session, pane = self.native_session()
        self.tmux.enable(pane)
        original = next(item.id for item in self.tmux.panes(self.tmux.pane(pane).window) if item.sidebar)
        created = self.tmux.run("new-window", "-t", session + ":", "-P", "-F", "#{pane_id}")
        result = self.tmux.enable(created)
        self.assertEqual(result.sidebars_added, 1)
        self.assertTrue(self.tmux.pane(original).sidebar)
        self.assertTrue(self.tmux.pane(created).active)

    def test_reenable_does_not_recreate_intentionally_unbound_keys(self):
        _, pane = self.native_session()
        self.tmux.run("bind-key", "v", "split-window", "-h")
        self.tmux.enable(pane)
        self.tmux.run("unbind-key", "v")
        self.tmux.enable(pane)
        with self.assertRaises(WorkmuxError):
            self.tmux.run("list-keys", "-T", "prefix", "v")

    def test_root_and_custom_tables_keep_keys_repeat_flags_and_notes(self):
        _, pane = self.native_session()
        note = "café price $5"
        self.tmux.run("bind-key", "-r", "-N", note, "-T", "root", "M-v", "split-window", "-h")
        self.tmux.run("bind-key", "-r", "-N", note, "-T", "custom-table", "v", "new-window")
        self.tmux.enable(pane)
        self.tmux.enable(pane)
        for table, key in (("root", "M-v"), ("custom-table", "v")):
            binding = self.tmux.run("list-keys", "-T", table, key)
            self.assertIn("dispatch", binding)
            self.assertIn("-r", binding)
            self.assertIn(note, self.tmux.run("list-keys", "-N", "-T", table, key))

    def test_multiline_binding_note_does_not_change_another_keys_note(self):
        _, pane = self.native_session()
        note = "first line\nc second line"
        self.tmux.run("bind-key", "-N", note, "v", "split-window", "-h")
        original_c = self.tmux.run("list-keys", "-N", "-T", "prefix", "c")
        self.tmux.enable(pane)
        self.tmux.enable(pane)
        self.assertIn(note, self.tmux.run("list-keys", "-N", "-T", "prefix", "v"))
        self.assertEqual(self.tmux.run("list-keys", "-N", "-T", "prefix", "c"), original_c)

    def test_unquoted_whitespace_table_serialization_is_left_unchanged_with_warning(self):
        _, pane = self.native_session()
        self.tmux.run("bind-key", "-T", "custom table", "v", "new-window")
        before = self.tmux.run("list-keys", "-T", "custom table", "v")
        result = self.tmux.enable(pane)
        self.assertEqual(self.tmux.run("list-keys", "-T", "custom table", "v"), before)
        self.assertTrue(any("Unrecognized" in warning for warning in result.warnings))

    def test_unsupported_bindings_remain_unchanged_after_reload_and_reenable(self):
        _, pane = self.native_session()
        self.tmux.run("bind-key", "v", "split-window", "-h")
        self.tmux.enable(pane)
        self.tmux.run("bind-key", "v", "split-window", "-f", "-h")
        native = self.tmux.run("list-keys", "-T", "prefix", "v")
        for _ in range(2):
            result = self.tmux.enable(pane)
            self.assertEqual(self.tmux.run("list-keys", "-T", "prefix", "v"), native)
            self.assertTrue(any("prefix/v" in warning for warning in result.warnings))

    def test_enable_preserves_zoom_and_window_focus(self):
        session, pane = self.native_session()
        self.tmux.run("split-window", "-h", "-t", pane)
        self.tmux.run("select-pane", "-t", pane)
        self.tmux.run("resize-pane", "-Z", "-t", pane)
        self.tmux.enable(pane)
        self.assertTrue(self.tmux.pane(pane).zoomed)
        self.assertTrue(self.tmux.pane(pane).active)
        self.assertEqual(self.tmux.pane(session + ":").id, pane)
        self.tmux.enable(pane)
        self.assertTrue(self.tmux.pane(pane).zoomed)

    def test_partial_sidebar_failure_rolls_back_without_killing_content(self):
        session, pane = self.native_session()
        self.tmux.run("new-window", "-t", session + ":")
        original_panes = self.tmux.run("list-panes", "-s", "-t", session, "-F", "#{pane_id}")
        original_bindings = self.tmux.run("list-keys")
        real_add = self.tmux.add_sidebar
        calls = 0

        def fail_second(target):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise WorkmuxError("injected sidebar failure")
            return real_add(target)

        with patch.object(self.tmux, "add_sidebar", side_effect=fail_second):
            with self.assertRaisesRegex(WorkmuxError, "injected sidebar"):
                self.tmux.enable(pane)
        self.assertEqual(self.tmux.run("list-panes", "-s", "-t", session, "-F", "#{pane_id}"), original_panes)
        self.assertEqual(self.tmux.run("list-keys"), original_bindings)
        self.assertEqual(self.tmux.run("show-options", "-qv", "-t", session, "@workmux-enabled"), "")
        self.assertEqual(self.tmux.enable(pane).sidebars_added, 2)

    def test_binding_state_write_failure_restores_original_bindings(self):
        session, pane = self.native_session()
        original_bindings = self.tmux.run("list-keys")
        real_run = self.tmux.run

        def fail_state_write(*args, **kwargs):
            if args[:3] == ("set-option", "-s", "@workmux-binding-state"):
                raise WorkmuxError("injected state write failure")
            return real_run(*args, **kwargs)

        with patch.object(self.tmux, "run", side_effect=fail_state_write):
            with self.assertRaisesRegex(WorkmuxError, "injected state write"):
                self.tmux.enable(pane)
        self.assertEqual(self.tmux.run("list-keys"), original_bindings)
        self.assertEqual(self.tmux.run("show-options", "-sqv", "@workmux-binding-state"), "")
        self.assertEqual(len(self.tmux.panes(self.tmux.pane(pane).window)), 1)
        self.assertEqual(self.tmux.run("show-options", "-qv", "-t", session, "@workmux-enabled"), "")

    def test_session_initial_window_uses_automatic_shell_name(self):
        session = self.tmux.new_session("new", self.temporary.name)
        content = self.tmux.content(self.tmux.pane(session + ":"))
        self.assertEqual(self.tmux.run("show-options", "-gwv", "automatic-rename"), "on")
        self.assertEqual(
            self.tmux.run("show-options", "-wv", "-t", content.window, "automatic-rename"),
            "",
        )
        command = self.tmux.run("display-message", "-p", "-t", content.id, "#{pane_current_command}")
        eventually(
            lambda: self.tmux.run(
                "display-message", "-p", "-t", content.window, "#{window_name}"
            ) == command,
            "initial window was not automatically named after its shell",
        )

    def test_session_creation_in_existing_server_does_not_apply_isolated_defaults(self):
        original, _ = self.native_session()
        self.tmux.run("set-option", "-g", "prefix", "C-a")
        self.tmux.run("set-option", "-g", "status-style", "bg=blue")
        created = self.tmux.new_session("new", self.temporary.name)
        self.assertEqual(self.tmux.run("show-options", "-gv", "prefix"), "C-a")
        self.assertEqual(self.tmux.run("show-options", "-gv", "status-style"), "bg=blue")
        self.assertEqual(self.tmux.run("show-options", "-qv", "-t", created, "@workmux-enabled"), "1")
        self.assertEqual(self.tmux.run("show-options", "-qv", "-t", original, "@workmux-enabled"), "")
        self.assertEqual(self.tmux.run("show-options", "-sqv", "@workmux-configured"), "")

    def test_new_sessions_on_integrated_server_do_not_reset_user_defaults(self):
        _, pane = self.native_session()
        self.tmux.run("set-option", "-g", "prefix", "C-a")
        self.tmux.enable(pane)
        binding = self.tmux.run("list-keys", "-T", "prefix", "c")
        created = self.tmux.new_session("new", self.temporary.name)
        self.assertEqual(self.tmux.run("show-options", "-gv", "prefix"), "C-a")
        self.assertEqual(self.tmux.run("list-keys", "-T", "prefix", "c"), binding)
        self.assertEqual(self.tmux.run("show-options", "-qv", "-t", created, "@workmux-enabled"), "1")

    def test_shared_windows_are_rejected_before_modification(self):
        session, pane = self.native_session("first")
        other, _ = self.native_session("second")
        self.tmux.run("link-window", "-s", self.tmux.pane(pane).window, "-t", other + ":")
        before = self.tmux.run("list-keys")
        with self.assertRaisesRegex(WorkmuxError, "shares windows"):
            self.tmux.enable(pane)
        self.assertEqual(self.tmux.run("list-keys"), before)
        self.assertEqual(self.tmux.run("show-options", "-qv", "-t", session, "@workmux"), "")

    def test_corrupt_binding_state_is_reported_without_modification(self):
        _, pane = self.native_session()
        self.tmux.run("set-option", "-s", "@workmux-binding-state", "not-json")
        before = self.tmux.run("list-keys")
        with self.assertRaisesRegex(WorkmuxError, "Invalid workmux binding state"):
            self.tmux.enable(pane)
        self.assertEqual(self.tmux.run("list-keys"), before)

    def test_native_new_window_preserves_name_directory_command_and_detached_flag(self):
        session, pane = self.native_session()
        self.tmux.run("bind-key", "v", "new-window", "-d", "-n", "user window", "-c", self.temporary.name,
                      "sleep 999")
        self.tmux.enable(pane)
        master, _, _ = self.attach(session)
        os.write(master, b"\x02v")
        eventually(lambda: len(self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}").splitlines()) == 2)
        window = self.tmux.run("list-windows", "-t", session, "-f", "#{==:#{window_name},user window}",
                               "-F", "#{window_id}")
        self.assertTrue(window, "the new window did not retain the requested name")

        def content_started():
            panes = self.tmux.panes(window)
            if len(panes) != 2 or sum(item.sidebar for item in panes) != 1:
                return False
            content = next(item for item in panes if not item.sidebar)
            # Pane creation can precede the child's directory change and command startup.
            return (content.directory == self.temporary.name
                    and self.tmux.run("display-message", "-p", "-t", content.id, "#{pane_current_command}") == "sleep")

        eventually(content_started, "the new window did not get a sidebar and start sleep in the requested directory")
        self.assertTrue(self.tmux.pane(pane).active)
        self.assertEqual(self.tmux.pane(session + ":").window, self.tmux.pane(pane).window)

    def assert_sidebar_layout(self, window, sidebar, pane_ids):
        rows = self.tmux.run(
            "list-panes", "-t", window, "-F",
            "#{pane_id} #{pane_left} #{pane_top} #{pane_width} #{pane_height} #{pane_in_mode}",
        ).splitlines()
        geometry = {fields[0]: list(map(int, fields[1:])) for fields in map(str.split, rows)}
        self.assertCountEqual(geometry, pane_ids)
        height = int(self.tmux.run("display-message", "-p", "-t", window, "#{window_height}"))
        self.assertEqual(geometry[sidebar], [0, 0, 36, height, 0])
        for pane_id, (x, y, width, pane_height, mode) in geometry.items():
            if pane_id != sidebar:
                self.assertGreaterEqual(x, 37)
                self.assertGreaterEqual(y, 0)
                self.assertLessEqual(y + pane_height, height)
                self.assertGreaterEqual(width, 2)
                self.assertEqual(mode, 0)
        return geometry

    def test_all_layouts_preserve_sidebar_panes_focus_and_main_identity(self):
        _, content, sidebar = self.session()
        right = self.tmux.split(content.id, "right")
        bottom = self.tmux.split(right, "down")
        ids = [content.id, sidebar.id, right, bottom]
        for preset in LAYOUTS:
            with self.subTest(preset=preset):
                self.tmux.retile(content.id, preset)
                geometry = self.assert_sidebar_layout(content.window, sidebar.id, ids)
                self.assertTrue(self.tmux.pane(bottom).active)
                if preset == "even-horizontal":
                    self.assertEqual({geometry[item][1] for item in (content.id, right, bottom)}, {0})
                elif preset == "even-vertical":
                    self.assertEqual({geometry[item][0] for item in (content.id, right, bottom)}, {37})
                elif preset.startswith("main-horizontal"):
                    self.assertEqual(geometry[content.id][2:4], [83, 24])
                    self.assertEqual(geometry[content.id][1], 16 if preset.endswith("mirrored") else 0)
                elif preset.startswith("main-vertical"):
                    self.assertEqual(geometry[content.id][2:4], [80, 40])
                    self.assertEqual(geometry[content.id][0], 40 if preset.endswith("mirrored") else 37)

    def test_layouts_repair_damage_from_native_presets_and_keep_sidebar_focus(self):
        _, content, sidebar = self.session()
        right = self.tmux.split(content.id, "right")
        self.tmux.run("select-layout", "-t", content.window, "even-vertical")
        self.tmux.run("swap-pane", "-d", "-s", sidebar.id, "-t", right)
        self.tmux.run("select-pane", "-t", sidebar.id)
        self.tmux.retile(sidebar.id, "tiled")
        self.assert_sidebar_layout(content.window, sidebar.id, [content.id, sidebar.id, right])
        self.assertTrue(self.tmux.pane(sidebar.id).active)

    def test_layouts_unzoom_and_preserve_content_focus(self):
        _, content, sidebar = self.session()
        right = self.tmux.split(content.id, "right")
        self.tmux.run("resize-pane", "-Z", "-t", right)
        self.tmux.retile(right, "even-vertical")
        self.assertFalse(self.tmux.pane(right).zoomed)
        self.assertTrue(self.tmux.pane(right).active)
        self.assert_sidebar_layout(content.window, sidebar.id, [content.id, sidebar.id, right])

    def test_layout_order_tracks_created_and_closed_content_panes(self):
        _, content, sidebar = self.session()
        right = self.tmux.split(content.id, "right")
        self.tmux.retile(content.id, "main-vertical-mirrored")
        bottom = self.tmux.split(content.id, "down")
        self.tmux.run("kill-pane", "-t", right)
        self.tmux.retile(content.id, "even-horizontal")
        self.assert_sidebar_layout(content.window, sidebar.id, [content.id, sidebar.id, bottom])
        order = self.tmux.run("show-options", "-wqv", "-t", content.window, "@workmux-pane-order")
        self.assertEqual(order.split(), [content.id, bottom])

    def test_impossible_layout_keeps_previous_geometry(self):
        _, content, _ = self.session()
        self.tmux.split(content.id, "right")
        self.tmux.split(content.id, "right")
        self.tmux.run("resize-window", "-t", content.window, "-y", "6")
        before = self.tmux.run("display-message", "-p", "-t", content.window, "#{window_layout}")
        with self.assertRaisesRegex(WorkmuxError, "Too little space"):
            self.tmux.retile(content.id, "even-vertical")
        after = self.tmux.run("display-message", "-p", "-t", content.window, "#{window_layout}")
        self.assertEqual(before, after)

    def test_one_content_pane_supports_every_layout(self):
        _, content, sidebar = self.session()
        for preset in LAYOUTS:
            self.tmux.retile(content.id, preset)
            self.assert_sidebar_layout(content.window, sidebar.id, [content.id, sidebar.id])

    def test_bindings_follow_entrypoint_updates_without_reconfiguration(self):
        session, content, _ = self.session()
        master, _, _ = self.attach(session)
        self.tmux.run("set-option", "-g", "repeat-time", "0")
        directory = Path(self.temporary.name) / "new installation"
        directory.mkdir()
        launcher = directory / "workmux"
        log = Path(self.temporary.name) / "entrypoint-calls"
        # Forward to this test's package without depending on a global installation.
        bootstrap = shlex.join(shlex.split(self.tmux.helper())[:-2])

        def install(version):
            launcher.write_text(
                "#!/bin/sh\n" + f"printf '%s\\n' {shlex.quote(version)} >> {shlex.quote(str(log))}\n"
                + f'exec {bootstrap} "$@"\n'
            )
            launcher.chmod(0o755)

        self.tmux.run("set-environment", "-g", "PATH", str(directory) + os.pathsep + os.environ["PATH"])
        original_binding = self.tmux.run("list-keys", "-T", "prefix", "%")
        self.assertIn('workmux --socket', original_binding)
        install("first")
        os.write(master, b"\x02%")
        eventually(lambda: len(self.tmux.panes(content.window)) == 3)
        install("second")
        os.write(master, b'\x02"')
        eventually(lambda: len(self.tmux.panes(content.window)) == 4)
        self.assertEqual(log.read_text().splitlines(), ["first", "second"])
        self.assertEqual(self.tmux.run("list-keys", "-T", "prefix", "%"), original_binding)

    def test_enabling_preserves_unrelated_bindings_and_options(self):
        self.session()
        self.tmux.run("bind-key", "c", "display-message", "custom-window")
        self.tmux.run("set-option", "-g", "status-position", "bottom")
        self.tmux.run("bind-key", "M-1", "select-layout", "even-horizontal")
        pane = self.tmux.pane(self.tmux.sessions()[0].id + ":")
        self.assertEqual(main(["--socket", self.socket, "enable", "--pane", pane.id]), 0)
        self.assertIn("custom-window", self.tmux.run("list-keys", "-T", "prefix", "c"))
        self.assertEqual(self.tmux.run("show-options", "-gv", "status-position"), "bottom")
        self.assertIn("workmux", self.tmux.run("list-keys", "-T", "prefix", "M-1"))
        self.assertIn("dispatch", self.tmux.run("list-keys", "-T", "prefix", "M-1"))

    def test_real_layout_shortcuts_retile_only_content(self):
        session, content, sidebar = self.session()
        right = self.tmux.split(content.id, "right")
        bottom = self.tmux.split(right, "down")
        master, _, _ = self.attach(session)
        self.tmux.run("set-option", "-g", "repeat-time", "0")
        presets = ("even-horizontal", "even-vertical", "main-horizontal", "main-vertical", "tiled",
                   "main-horizontal-mirrored", "main-vertical-mirrored")
        for number, preset in enumerate(presets, 1):
            os.write(master, b"\x02\x1b" + str(number).encode())
            eventually(lambda: self.tmux.run(
                "show-options", "-wqv", "-t", content.window, "@workmux-layout",
            ) == preset)
            self.assert_sidebar_layout(content.window, sidebar.id, [content.id, sidebar.id, right, bottom])
        os.write(master, b"\x02 ")
        eventually(lambda: self.tmux.run(
            "show-options", "-wqv", "-t", content.window, "@workmux-layout",
        ) == "tiled")
        os.write(master, b"\x02\x1b ")
        eventually(lambda: self.tmux.run(
            "show-options", "-wqv", "-t", content.window, "@workmux-layout",
        ) == "main-vertical-mirrored")
        self.assert_sidebar_layout(content.window, sidebar.id, [content.id, sidebar.id, right, bottom])

    def test_creation_uses_stable_ids_and_one_live_sidebar_per_window(self):
        session_id, content, sidebar = self.session("My Project")
        session = self.tmux.sessions()[0]
        self.assertEqual(session.id, session_id)
        self.assertEqual(session.name, "My Project")
        self.assertEqual(sidebar.width, 36)
        self.assertEqual(self.tmux.run("show-options", "-gv", "status-position"), "top")
        eventually(lambda: self.tmux.run("capture-pane", "-p", "-t", sidebar.id).startswith("\n ›1:My Project"))
        self.assertNotIn("SESSIONS", self.tmux.run("capture-pane", "-p", "-t", sidebar.id))
        window_content = self.tmux.new_window(content.id, "editor")
        panes = self.tmux.panes(self.tmux.pane(window_content).window)
        self.assertEqual(sum(pane.sidebar for pane in panes), 1)
        self.assertEqual(self.tmux.pane(session_id + ":").id, window_content)
        for pane in panes:
            if not pane.sidebar:
                self.assertEqual(pane.directory, self.temporary.name)

    def test_splitting_from_sidebar_preserves_full_height_and_restores_content(self):
        _, content, sidebar = self.session()
        self.tmux.toggle_sidebar(content.id)
        self.assertTrue(self.tmux.pane(sidebar.id).active)
        right = self.tmux.split(sidebar.id, "right")
        self.tmux.split(right, "down")
        panes = self.tmux.panes(content.window)
        self.assertEqual(len(panes), 4)
        self.assertEqual(sum(pane.sidebar for pane in panes), 1)
        self.assertEqual(self.tmux.pane(sidebar.id).width, 36)
        sidebar_height = self.tmux.run("display-message", "-p", "-t", sidebar.id, "#{pane_height}")
        window_height = self.tmux.run("display-message", "-p", "-t", sidebar.id, "#{window_height}")
        self.assertEqual(sidebar_height, window_height)
        active = self.tmux.pane(content.window)
        self.tmux.toggle_sidebar(active.id)
        self.tmux.toggle_sidebar(sidebar.id)
        self.assertTrue(self.tmux.pane(active.id).active)

    def test_validation_does_not_create_extra_sessions(self):
        self.session()
        for label, directory in (("project-a", self.temporary.name), ("bad:name", self.temporary.name),
                                 ("new", self.temporary.name + "/missing")):
            with self.assertRaises(WorkmuxError):
                self.tmux.new_session(label, directory)
        self.assertEqual(len(self.tmux.sessions()), 1)

    def test_session_names_and_sidebar_positions_follow_name_order(self):
        beta, _, sidebar = self.session("beta")
        alpha, _, _ = self.session("alpha")
        self.assertEqual(
            [(session.id, session.name) for session in self.tmux.sessions()],
            [(alpha, "alpha"), (beta, "beta")],
        )
        eventually(lambda: self.tmux.run("capture-pane", "-p", "-t", sidebar.id).startswith(
            "\n  1:alpha\n ›2:beta"
        ))
        self.tmux.run("rename-session", "-t", beta, "aardvark")
        eventually(lambda: self.tmux.run("capture-pane", "-p", "-t", sidebar.id).startswith(
            "\n ›1:aardvark\n  2:alpha"
        ))

    def test_previous_session_dash_is_undimmed_and_matches_native_last_session(self):
        first, _, first_sidebar = self.session("first")
        second, _, second_sidebar = self.session("second")
        _, _, client = self.attach(first)

        def shows(sidebar, label, *, previous=False):
            output = self.tmux.run("capture-pane", "-ep", "-t", sidebar.id)
            prefix = "\x1b[2m \x1b[0m-\x1b[2m" if previous else "\x1b[2m  "
            return f"{prefix}{label}\x1b[0m" in output.replace("\x1b[0;2m", "\x1b[2m").splitlines()

        eventually(lambda: shows(first_sidebar, "2:second"))
        self.tmux.run("switch-client", "-c", client, "-t", second)
        eventually(lambda: shows(second_sidebar, "1:first", previous=True))
        self.tmux.run("switch-client", "-c", client, "-l")
        self.assertEqual(self.client_session(client), first)
        eventually(lambda: shows(first_sidebar, "2:second", previous=True))

        # The two clients in the same session have distinct histories.
        self.attach(first)
        eventually(lambda: shows(first_sidebar, "2:second"))

    def fake_pi(self):
        # Pi sets its process title via Node. Exercise tmux's real detection without model calls.
        if not shutil.which("node"):
            self.skipTest("Node is needed for the Pi process stand-in")
        return shlex.join(["exec", "node", "-e", "process.title = 'pi'; process.stdin.resume()"])

    def test_pi_reload_uses_pane_mailboxes_and_counts_matching_receipts_only(self):
        pi = self.fake_pi()
        first, ready = self.native_session("ready", pi)
        second, busy = self.native_session("busy", pi)
        _, unconfirmed = self.native_session("unconfirmed", pi)
        _, claimed = self.native_session("claimed", pi)
        _, unregistered = self.native_session("unregistered", pi)
        _, other = self.native_session("other")
        self.tmux.run("link-window", "-ds", first + ":", "-t", second + ":4")

        token_option = "@workmux-pi-reload-token"
        request_option = "@workmux-pi-reload-request"
        result_option = "@workmux-pi-reload-result"
        for index, pane in enumerate((ready, busy, unconfirmed, claimed), 1):
            self.tmux.run("set-option", "-p", "-t", pane, token_option, str(index) * 32)
        # Ignore stale registration metadata in a pane where Pi is no longer running.
        self.tmux.run("set-option", "-p", "-t", other, token_option, "5" * 32)
        for pane in (ready, busy, unconfirmed, claimed, unregistered):
            eventually(lambda: self.tmux.run("display-message", "-pt", pane, "#{pane_current_command}") == "pi")
        expired = f"{'1' * 32}:{'a' * 32}:1"
        claim = f"{'4' * 32}:{'b' * 32}:{time.time_ns() // 1_000_000 + 30000}"
        self.tmux.run("set-option", "-p", "-t", ready, request_option, expired)
        self.tmux.run("set-option", "-p", "-t", claimed, request_option, claim)

        def option(pane, name):
            return self.tmux.run("show-options", "-pqv", "-t", pane, name)

        def new_request(pane, previous=""):
            return eventually(lambda: value if (value := option(pane, request_option)) != previous else None)

        with ThreadPoolExecutor(max_workers=1) as executor:
            batch = executor.submit(request_panes, self.tmux, timeout=2)
            ready_request = new_request(ready, expired)
            busy_request = new_request(busy)
            new_request(unconfirmed)
            self.tmux.run("wait-for", "workmux-pi-reload-" + "1" * 32)
            self.tmux.run("set-option", "-p", "-t", ready, result_option,
                          ready_request.split(":")[1] + ":applied")
            self.tmux.run("set-option", "-p", "-t", busy, result_option,
                          busy_request.split(":")[1] + ":busy")
            self.tmux.run("set-option", "-p", "-t", unconfirmed, result_option, "a" * 32 + ":applied")
            self.assertEqual(batch.result(), [("busy", "0.0", busy, "Skipped: busy"),
                                              ("busy, ready", "4.0, 0.0", ready, "Applied"),
                                              ("claimed", "0.0", claimed, "Already requested"),
                                              ("unconfirmed", "0.0", unconfirmed, "No response"),
                                              ("unregistered", "0.0", unregistered, "No reload handler")])
        for pane in (ready, busy, unconfirmed):
            self.assertEqual(option(pane, request_option), "")
            self.assertEqual(option(pane, result_option), "")
        self.assertEqual(option(claimed, request_option), claim)
        self.assertEqual(option(other, request_option), "")

    def test_pi_restart_shares_mailboxes_and_requires_replacement_receipts(self):
        pi = self.fake_pi()
        first, ready = self.native_session("ready", pi)
        second, busy = self.native_session("busy", pi)
        panes = {name: self.native_session(name, pi)[1] for name in
                 ("reload-only", "wrong-capability", "unconfirmed", "progress", "claimed", "closing")}
        self.tmux.run("link-window", "-ds", first + ":", "-t", second + ":4")
        token_option, capability = "@workmux-pi-reload-token", "@workmux-pi-restart-token"
        request_option, result_option = "@workmux-pi-reload-request", "@workmux-pi-reload-result"
        for index, pane in enumerate((ready, busy, *panes.values()), 1):
            token = f"{index:032x}"
            self.tmux.run("set-option", "-p", "-t", pane, token_option, token)
            if pane != panes["reload-only"]:
                self.tmux.run("set-option", "-p", "-t", pane, capability,
                              "f" * 32 if pane == panes["wrong-capability"] else token)
            eventually(lambda: self.tmux.run("display-message", "-pt", pane, "#{pane_current_command}") == "pi")
        expired = f"{'0' * 31}1:{'a' * 32}:1"
        claim = f"{'0' * 31}7:{'b' * 32}:{time.time_ns() // 1_000_000 + 30000}"
        self.tmux.run("set-option", "-p", "-t", ready, request_option, expired)
        self.tmux.run("set-option", "-p", "-t", panes["claimed"], request_option, claim)
        def option(pane, name):
            return self.tmux.run("show-options", "-pqv", "-t", pane, name)
        def advertised(pane, previous=""):
            return eventually(lambda: value if (value := option(pane, request_option)) != previous else None)
        newer = f"{'e' * 32}:{'d' * 32}:{time.time_ns() // 1_000_000 + 30000}:restart"
        with ThreadPoolExecutor(max_workers=1) as executor:
            batch = executor.submit(request_panes, self.tmux, "restart", timeout=2)
            requests = {pane: advertised(pane, expired if pane == ready else "") for pane in
                        (ready, busy, panes["unconfirmed"], panes["progress"], panes["closing"])}
            self.assertTrue(all(value.endswith(":restart") for value in requests.values()))
            # A replacement advertises a fresh listener; the old request's cleanup must not clear it.
            for name in (token_option, capability):
                self.tmux.run("set-option", "-p", "-t", ready, name, "c" * 32)
            for pane, status in ((ready, "restarted"), (busy, "busy"),
                                 (panes["unconfirmed"], "applied"), (panes["progress"], "restarting:123")):
                self.tmux.run("set-option", "-p", "-t", pane, result_option, requests[pane].split(":")[1] + ":" + status)
            # A later caller owns this mailbox now; cleanup may not remove its request or result.
            self.tmux.run("set-option", "-p", "-t", panes["progress"], request_option, newer)
            self.tmux.run("set-option", "-p", "-t", panes["progress"], result_option, "d" * 32 + ":restarted")
            self.tmux.run("kill-pane", "-t", panes["closing"])
            self.assertEqual(batch.result(), sorted([
                ("busy", "0.0", busy, "Skipped: busy"), ("busy, ready", "4.0, 0.0", ready, "Applied"),
                ("claimed", "0.0", panes["claimed"], "Already requested"),
                ("closing", "0.0", panes["closing"], "Pane closed"),
                ("progress", "0.0", panes["progress"], "No response"),
                ("reload-only", "0.0", panes["reload-only"], "No restart handler"),
                ("unconfirmed", "0.0", panes["unconfirmed"], "No response"),
                ("wrong-capability", "0.0", panes["wrong-capability"], "No restart handler"),
            ]))
        for pane in (ready, busy, panes["unconfirmed"]):
            self.assertEqual(option(pane, request_option), "")
            self.assertEqual(option(pane, result_option), "")
        self.assertEqual(option(ready, token_option), "c" * 32)
        self.assertEqual(option(ready, capability), "c" * 32)
        self.assertEqual(option(panes["claimed"], request_option), claim)
        self.assertEqual(option(panes["progress"], request_option), newer)
        self.assertEqual(option(panes["progress"], result_option), "d" * 32 + ":restarted")

    def test_pi_reload_and_restart_compete_for_one_live_mailbox(self):
        from workmux import pi_reload
        _, pane = self.native_session("compete", self.fake_pi())
        for option in ("@workmux-pi-reload-token", "@workmux-pi-restart-token"):
            self.tmux.run("set-option", "-p", "-t", pane, option, "a" * 32)
        eventually(lambda: self.tmux.run("display-message", "-pt", pane, "#{pane_current_command}") == "pi")
        barrier = threading.Barrier(2)
        advertise = pi_reload._advertise
        def simultaneous(*args):
            barrier.wait(timeout=5)
            return advertise(*args)
        with patch("workmux.pi_reload._advertise", side_effect=simultaneous), ThreadPoolExecutor(max_workers=2) as executor:
            batches = [executor.submit(request_panes, self.tmux, action, timeout=2) for action in ("reload", "restart")]
            request = eventually(lambda: self.tmux.run("show-options", "-pqv", "-t", pane, "@workmux-pi-reload-request"))
            status = "restarted" if request.endswith(":restart") else "applied"
            self.tmux.run("set-option", "-p", "-t", pane, "@workmux-pi-reload-result", request.split(":")[1] + ":" + status)
            self.assertEqual(sorted(batch.result()[0][-1] for batch in batches), ["Applied", "Handler or request changed"])
        for option in ("@workmux-pi-reload-request", "@workmux-pi-reload-result"):
            self.assertEqual(self.tmux.run("show-options", "-pqv", "-t", pane, option), "")

    def test_pi_restart_advertisement_rechecks_live_capability_and_foreground(self):
        from workmux.pi_reload import _advertise, _panes
        _, pane = self.native_session("guard", self.fake_pi())
        token, capability, mailbox = "@workmux-pi-reload-token", "@workmux-pi-restart-token", "@workmux-pi-reload-request"
        eventually(lambda: self.tmux.run("display-message", "-pt", pane, "#{pane_current_command}") == "pi")
        for mutation in (capability, token, mailbox, "foreground"):
            for name in (token, capability):
                self.tmux.run("set-option", "-p", "-t", pane, name, "a" * 32)
            self.tmux.run("set-option", "-pqu", "-t", pane, mailbox)
            snapshot = _panes(self.tmux)[pane]
            if mutation == "foreground":
                self.tmux.run("respawn-pane", "-k", "-t", pane, "sleep 60")
                eventually(lambda: self.tmux.run("display-message", "-pt", pane, "#{pane_current_command}") != "pi")
            else:
                self.tmux.run("set-option", "-p", "-t", pane, mutation, "b" * 32)
            self.assertEqual(_advertise(self.tmux, snapshot, f"{'a' * 32}:{'c' * 32}:1:restart", "restart"),
                             "Handler or request changed")
            self.assertEqual(self.tmux.run("show-options", "-pqv", "-t", pane, mailbox),
                             "b" * 32 if mutation == mailbox else "")

    def test_pi_reload_cli_prints_an_empty_state_or_boxed_rows(self):
        def reload_output():
            return subprocess.run(["workmux", "--socket", self.socket, "pi", "reload"],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  check=True, timeout=10).stdout

        self.native_session("other")
        self.assertEqual(reload_output(), "No running Pi panes.\n")
        _, pane = self.native_session("作業", self.fake_pi())
        eventually(lambda: self.tmux.run("display-message", "-pt", pane, "#{pane_current_command}") == "pi")
        self.assertEqual(reload_output().splitlines(), [
            "┌─────────┬───────┬─────────┬───────────────────┐",
            "│ Session │ Index │ Pane ID │ Result            │",
            "├─────────┼───────┼─────────┼───────────────────┤",
            f"│ 作業    │ 0.0   │ {pane:<7} │ No reload handler │",
            "└─────────┴───────┴─────────┴───────────────────┘",
        ])

    def test_pi_restart_cli_prints_an_empty_state_or_handler_rows(self):
        def output():
            return subprocess.run(["workmux", "--socket", self.socket, "pi", "restart"],
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  check=True, timeout=15).stdout
        self.native_session("other")
        self.assertEqual(output(), "No running Pi panes.\n")
        _, pane = self.native_session("native", self.fake_pi())
        eventually(lambda: self.tmux.run("display-message", "-pt", pane, "#{pane_current_command}") == "pi")
        table = output()
        self.assertIn("Session", table)
        self.assertIn("Index", table)
        self.assertIn("Pane ID", table)
        self.assertIn("Result", table)
        self.assertIn(pane, table)
        self.assertIn("No restart handler", table)

    @unittest.skipUnless(shutil.which("less"), "less is needed for the Pi reload popup")
    def test_pi_reload_popup_binding_shows_completed_results_on_the_invoking_client(self):
        self.assert_pi_request_popup("reload")

    @unittest.skipUnless(shutil.which("less"), "less is needed for the Pi restart popup")
    def test_pi_restart_popup_binding_shows_completed_results_on_the_invoking_client(self):
        self.assert_pi_request_popup("restart")

    def assert_pi_request_popup(self, action):
        help_output = subprocess.run(["less", "--help"], capture_output=True, check=True, timeout=5)
        if b"--mouse" not in help_output.stdout:
            self.skipTest("less does not support --mouse")
        self.socket = str(Path(self.temporary.name) / "socket ' $(echo nope); $TOKEN")
        self.tmux = Tmux(socket=self.socket)
        # The invoking client is not the newest client, and the agent to reload
        # is on the other client's session. The result still belongs to the caller.
        caller, caller_pane = self.native_session("caller", "sleep 60")
        agent_session, pane = self.native_session("ready", self.fake_pi())
        request = "@workmux-pi-reload-request"
        self.tmux.run("set-option", "-p", "-t", pane, "@workmux-pi-reload-token", "1" * 32)
        if action == "restart":
            self.tmux.run("set-option", "-p", "-t", pane, "@workmux-pi-restart-token", "1" * 32)
        eventually(lambda: self.tmux.run("display-message", "-pt", pane, "#{pane_current_command}") == "pi")
        title = f"Pi {action}".encode()
        self.tmux.run("source-file", "-", input=(
            "bind-key M-r run-shell -b 'workmux --socket #{q:socket_path} "
            f"pi {action} --popup #{{q:client_name}} 2>&1'\n"
        ))
        caller_output, other_output = bytearray(), bytearray()
        master, _, client = self.attach(caller, caller_output)
        self.attach(agent_session, other_output)
        os.write(master, b"\x02\x1br")
        advertised = eventually(lambda: self.tmux.run("show-options", "-pqv", "-t", pane, request),
                                "popup binding did not request the reload")
        self.assertNotIn(title, caller_output)
        self.assertEqual(advertised.endswith(":restart"), action == "restart")
        self.tmux.run("set-option", "-p", "-t", pane, "@workmux-pi-reload-result",
                      advertised.split(":")[1] + (":restarted" if action == "restart" else ":applied"))

        try:
            eventually(lambda: title in caller_output and b"Applied" in caller_output,
                       "completed result did not appear on the invoking client")
        except AssertionError as error:
            self.fail(f"{error}: caller={bytes(caller_output)!r}, other={bytes(other_output)!r}")
        self.assertNotIn(title, other_output)
        os.write(master, b"q")
        # A native binding can run again only once the popup is dismissed.
        self.tmux.run("bind-key", "F6", "set-option", "-p", "-t", caller_pane, "@popup-dismissed", "yes")
        os.write(master, b"\x02\x1b[17~")
        eventually(lambda: self.tmux.run("show-options", "-pqv", "-t", caller_pane, "@popup-dismissed") == "yes",
                   "q did not return control to the invoking tmux client")
        self.assertEqual(self.client_session(client), caller)

    @unittest.skipUnless(shutil.which("pi"), "Pi is not installed")
    def test_pi_reload_reloads_native_tui_and_preserves_a_draft(self):
        agent_dir = Path(self.temporary.name) / "pi-agent"
        install_pi(str(agent_dir))
        (agent_dir / "settings.json").write_text('{"defaultProjectTrust":"always"}')
        environment = [arg for key in ("DATA", "CACHE", "STATE")
                       for arg in ("-e", f"XDG_{key}_HOME={Path(self.temporary.name) / key.lower()}")]
        pane = self.tmux.run("new-session", "-d", "-s", "pi-native", "-P", "-F", "#{pane_id}",
                             "-c", self.temporary.name, "-x", "120", "-y", "40", *environment,
                             "-e", "PI_CODING_AGENT_DIR=" + str(agent_dir), "pi --offline --no-session")

        def registration():
            return self.tmux.run("show-options", "-pqv", "-t", pane, "@workmux-pi-reload-token")

        first_token = eventually(registration, "Pi did not register its reload handler")
        self.assertEqual(request_panes(self.tmux), [("pi-native", "0.0", pane, "Applied")])
        eventually(lambda: registration() not in ("", first_token), "Pi did not register after reload")
        capture = lambda: self.tmux.run("capture-pane", "-p", "-t", pane)
        eventually(lambda: "Reloaded keybindings" in capture(), "Pi did not finish redrawing after reload")
        self.tmux.run("send-keys", "-l", "-t", pane, "my unsent draft")
        try:
            eventually(lambda: "my unsent draft" in capture(), "Pi did not render the draft")
        except AssertionError as error:
            self.fail(f"{error}: {capture()!r}")
        self.assertEqual(request_panes(self.tmux), [("pi-native", "0.0", pane, "Skipped: draft")])
        self.assertIn("my unsent draft", capture())

    def test_session_name_collision_preserves_native_session(self):
        native, pane = self.native_session("taken")
        with self.assertRaisesRegex(WorkmuxError, "duplicate session"):
            self.tmux.new_session("taken", self.temporary.name)
        self.assertEqual(self.tmux.pane(pane).session, native)
        self.assertEqual(self.tmux.sessions(), [])

    def test_manually_renamed_session_does_not_break_session_creation(self):
        first, _, _ = self.session()
        self.tmux.run("rename-session", "-t", first, "manual-name")
        second, _, _ = self.session("next")
        self.assertEqual(len(self.tmux.sessions()), 2)
        self.assertNotEqual(first, second)

    def test_directory_shell_metacharacters_are_literal(self):
        directory = Path(self.temporary.name) / "source ' ; $(echo nope)"
        directory.mkdir()
        session = self.tmux.new_session("safe", str(directory))
        self.assertEqual(self.tmux.pane(session + ":").directory, str(directory))
        self.assertEqual(self.tmux.sessions()[0].directory, str(directory))

    def test_real_prefix_bindings_and_picker_switch_sessions(self):
        first, content, sidebar = self.session("first")
        second, _, _ = self.session("second")
        master, _, client = self.attach(first)
        self.tmux.run("set-option", "-g", "repeat-time", "0")
        # Actual terminal input exercises generated run-shell commands and quoting.
        os.write(master, b"\x02c")
        eventually(lambda: len(self.tmux.run("list-windows", "-t", first, "-F", "#{window_id}").splitlines()) == 2)
        window = eventually(lambda: (pane if (pane := self.tmux.pane(first + ":")).window != content.window
                                  and len(self.tmux.panes(pane.window)) == 2 else None),
                         "new window was not selected with its sidebar ready")
        os.write(master, b"\x02%")
        eventually(lambda: len(self.tmux.panes(window.window)) == 3)
        os.write(master, b'\x02"')
        eventually(lambda: len(self.tmux.panes(window.window)) == 4)
        modes = self.tmux.run("list-panes", "-s", "-t", first, "-F", "#{pane_in_mode}")
        self.assertTrue(all(mode == "0" for mode in modes.splitlines()), modes)
        os.write(master, b"\x02s")
        eventually(lambda: self.tmux.pane(first + ":").sidebar)
        selected_sidebar = self.tmux.pane(first + ":")
        # Wait for both rows before navigating; the first snapshot may predate the second session.
        eventually(lambda: self.tmux.run("capture-pane", "-p", "-t", selected_sidebar.id)
                   .splitlines()[:3] == ["", " ›1:first", "  2:second"])
        self.tmux.run("send-keys", "-t", selected_sidebar.id, "Down", "Enter")
        eventually(lambda: self.client_session(client) == second)
        self.assertFalse(self.tmux.pane(second + ":").sidebar)
        self.tmux.run("switch-client", "-c", client, "-t", first)
        self.assertEqual(self.tmux.pane(first + ":").window, window.window)

    def test_sidebar_width_follows_global_option_and_rejects_manual_resizing(self):
        self.native_session()
        self.tmux.run("set-option", "-g", "@workmux-sidebar-width", "28")
        session = self.tmux.new_session("sized", self.temporary.name)
        sidebar = next(pane for pane in self.tmux.panes(session + ":") if pane.sidebar)
        self.assertEqual(sidebar.width, 28)

        self.tmux.run("set-option", "-g", "@workmux-sidebar-width", "44")
        eventually(lambda: self.tmux.pane(sidebar.id).width == 44)

        self.tmux.run("resize-pane", "-t", sidebar.id, "-x", "30")
        eventually(lambda: self.tmux.pane(sidebar.id).width == 44)
        self.assertEqual(
            self.tmux.run("show-options", "-gqv", "@workmux-sidebar-width"), "44"
        )

    def test_resizing_restores_sidebar_width_and_zoom_does_not_fight_it(self):
        session, content, sidebar = self.session()
        master, client, _ = self.attach(session)
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 80, 0, 0))
        os.kill(client.pid, signal.SIGWINCH)
        eventually(lambda: self.tmux.pane(sidebar.id).window_width == 80)
        eventually(lambda: self.tmux.pane(sidebar.id).width == 36)
        self.tmux.run("resize-pane", "-Z", "-t", content.id)
        self.tmux.repair_width(sidebar.id)
        self.assertTrue(self.tmux.pane(sidebar.id).zoomed)
        self.tmux.run("resize-pane", "-Z", "-t", content.id)
        eventually(lambda: self.tmux.pane(sidebar.id).width == 36)
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 40, 0, 0))
        os.kill(client.pid, signal.SIGWINCH)
        eventually(lambda: self.tmux.pane(sidebar.id).window_width == 40)
        eventually(lambda: self.tmux.pane(sidebar.id).width == 20)

    def test_mouse_wheel_scrolls_sidebar_without_selecting_and_clicks_scrolled_row(self):
        first, content, sidebar = self.session("repo-00")
        self.tmux.run("set-option", "-s", "focus-events", "on")
        sessions = [first]
        for index in range(1, 12):
            session, _, _ = self.session(f"repo-{index:02}")
            sessions.append(session)
        master, client_process, client = self.attach(first)
        fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 120, 0, 0))
        os.kill(client_process.pid, signal.SIGWINCH)
        eventually(lambda: self.tmux.run("display-message", "-p", "-t", sidebar.id,
                                         "#{pane_height}") == "11")

        def first_row_is(text):
            return self.tmux.run("capture-pane", "-p", "-t", sidebar.id).splitlines()[1].strip() == text

        eventually(lambda: first_row_is("›1:repo-00"))
        eventually(lambda: self.tmux.run("capture-pane", "-p", "-t", sidebar.id).splitlines()[7:]
                   == ["  7:repo-06"], "sidebar did not redraw at the new height")
        # SGR wheel events over the sidebar while a content pane has focus.
        os.write(master, b"\x1b[<65;3;3M")
        eventually(lambda: first_row_is("4:repo-03"), "wheel-down did not scroll three rows")
        time.sleep(0.6)  # A periodic snapshot must not restore the current session row.
        self.assertTrue(first_row_is("4:repo-03"))
        self.assertEqual(self.client_session(client), first)
        self.assertTrue(self.tmux.pane(content.id).active)
        os.write(master, b"\x1b[<64;3;3M")
        eventually(lambda: first_row_is("›1:repo-00"), "wheel-up did not restore the top")
        os.write(master, b"\x1b[<65;3;3M")
        eventually(lambda: first_row_is("4:repo-03"))
        # Click the first visible row; its target is session 3, not session 0.
        os.write(master, b"\x1b[<0;3;3M\x1b[<0;3;3m")
        eventually(lambda: self.client_session(client) == sessions[3])
        self.assertFalse(self.tmux.pane(sessions[3] + ":").sidebar)

    def test_mouse_click_selects_session_from_content_focus(self):
        first, content, sidebar = self.session("first")
        second, _, _ = self.session("second")
        self.tmux.run("set-option", "-s", "focus-events", "on")
        master, _, client = self.attach(first)
        eventually(lambda: self.tmux.run("capture-pane", "-p", "-t", sidebar.id)
                   .splitlines()[:3] == ["", " ›1:first", "  2:second"])
        # Second session is pane row 2, plus one top status row (SGR coordinates are 1-based).
        os.write(master, b"\x1b[<0;3;4M\x1b[<0;3;4m")
        eventually(lambda: self.client_session(client) == second)
        self.assertFalse(self.tmux.pane(second + ":").sidebar)
        self.assertTrue(self.tmux.pane(content.id).active)
        other = next(item for item in self.tmux.panes(self.tmux.pane(second + ":").window) if item.sidebar)
        eventually(lambda: self.tmux.run("capture-pane", "-p", "-t", other.id).startswith("\n -1:first"))
        # The first session is on pane row 1, below the restored blank row.
        os.write(master, b"\x1b[<0;3;3M\x1b[<0;3;3m")
        eventually(lambda: self.client_session(client) == first)
        self.assertFalse(self.tmux.pane(first + ":").sidebar)

    def test_sidebar_focus_returns_to_the_actual_previous_content_pane(self):
        session, content, sidebar = self.session()
        other = self.tmux.split(content.id, "down")
        self.tmux.run("set-option", "-s", "focus-events", "on")
        master, _, _ = self.attach(session)
        for target in (content.id, other, content.id):
            # Native navigation does not update workmux's saved content option.
            self.tmux.run("select-pane", "-t", target)
            self.tmux.run("select-pane", "-t", sidebar.id)
            eventually(lambda: self.tmux.pane(target).active,
                       "sidebar did not return focus to the previous content pane")
        self.tmux.run("set-hook", "-ag", "pane-focus-in", "set-option -s @focus-observed yes")
        self.tmux.run("select-pane", "-t", other)
        eventually(lambda: self.tmux.run("show-options", "-sqv", "@focus-observed") == "yes")
        self.tmux.run("set-option", "-su", "@focus-observed")
        # With the final content pane selected, prefix+o cycles to the sidebar.
        os.write(master, b"\x02o")
        eventually(lambda: self.tmux.run("show-options", "-sqv", "@focus-observed") == "yes")
        eventually(lambda: self.tmux.pane(other).active)
        # A stale queued event must not change an already-active content pane.
        self.tmux.run("set-hook", "-R", "-t", sidebar.id, "pane-focus-in")
        self.assertTrue(self.tmux.pane(other).active)

    def test_sidebar_focus_recovery_preserves_intentional_sidebar_navigation(self):
        session, content, sidebar = self.session()
        active = self.tmux.split(content.id, "down")
        previous = self.tmux.split(active, "right")
        background = self.tmux.split(previous, "down")
        self.tmux.run("select-pane", "-t", previous)
        self.assertEqual(self.tmux.run("show-options", "-sv", "focus-events"), "off")
        self.tmux.run("select-pane", "-t", sidebar.id)
        self.tmux.run("kill-pane", "-t", background)
        self.assertEqual(self.tmux.pane(session + ":").id, sidebar.id)
        # The sidebar is now tmux's last pane. If the active pane is removed,
        # keep focus on content rather than returning to the sidebar.
        self.tmux.run("select-pane", "-t", active)
        self.tmux.run("kill-pane", "-t", active)
        eventually(lambda: self.tmux.pane(session + ":").id == previous)

    def test_sidebar_focus_returns_on_attach_without_an_active_pane_change(self):
        session, content, sidebar = self.session()
        self.tmux.run("select-pane", "-t", sidebar.id)
        self.tmux.run("set-option", "-s", "focus-events", "on")
        self.attach(session)
        eventually(lambda: self.tmux.pane(content.id).active)

    def test_blank_sidebar_click_returns_focus(self):
        session, content, sidebar = self.session()
        self.tmux.run("set-option", "-s", "focus-events", "on")
        self.tmux.run("set-hook", "-ag", "pane-focus-in", "set-option -s @focus-observed yes")
        master, _, _ = self.attach(session)
        eventually(lambda: self.tmux.run("show-options", "-sqv", "@focus-observed") == "yes")
        eventually(lambda: self.tmux.run("display-message", "-p", "-t", sidebar.id,
                                         "#{mouse_any_flag}") == "1")
        self.tmux.run("set-option", "-su", "@focus-observed")
        os.write(master, b"\x1b[<0;3;8M\x1b[<0;3;8m")
        eventually(lambda: self.tmux.run("show-options", "-sqv", "@focus-observed") == "yes")
        eventually(lambda: self.tmux.pane(content.id).active)
        self.assertEqual(self.tmux.pane(session + ":").id, content.id)

    def test_focus_hook_ignores_unowned_panes_and_sidebar_only_windows(self):
        session, content, sidebar = self.session()
        self.assertEqual(self.tmux.run("show-options", "-sv", "focus-events"), "off")
        self.tmux.run("select-pane", "-t", sidebar.id)
        self.assertTrue(self.tmux.pane(sidebar.id).active)  # Keyboard access with focus-events off.
        self.tmux.run("set-option", "-pu", "-t", sidebar.id, "@workmux-sidebar")
        self.tmux.run("set-hook", "-R", "-t", sidebar.id, "pane-focus-in")
        self.assertTrue(self.tmux.pane(sidebar.id).active)
        _, pane = self.native_session("unmanaged")
        self.tmux.run("split-window", "-d", "-h", "-t", pane)
        self.tmux.run("set-option", "-p", "-t", pane, "@workmux-sidebar", "1")
        self.tmux.run("set-hook", "-R", "-t", pane, "pane-focus-in")
        self.assertTrue(self.tmux.pane(pane).active)
        self.tmux.run("set-option", "-p", "-t", sidebar.id, "@workmux-sidebar", "1")
        # Replace the UI so its ordinary empty-window cleanup does not close this fixture.
        self.tmux.run("respawn-pane", "-k", "-t", sidebar.id, "sleep 600")
        self.tmux.run("kill-pane", "-t", content.id)
        self.tmux.run("set-option", "-s", "focus-events", "on")
        self.attach(session)
        self.tmux.run("set-hook", "-R", "-t", sidebar.id, "pane-focus-in")
        self.assertTrue(self.tmux.pane(sidebar.id).active)
        self.assertEqual(len(self.tmux.panes(sidebar.window)), 1)

    def test_session_and_window_navigation_bindings_work_from_terminal(self):
        first, original, _ = self.session("first")
        second, _, _ = self.session("second")
        window = self.tmux.new_window(original.id, "editor")
        master, _, client = self.attach(first)
        self.tmux.run("set-option", "-g", "repeat-time", "0")
        os.write(master, b"\x02\x1b[D")
        eventually(lambda: self.tmux.pane(first + ":").window == original.window)
        os.write(master, b"\x02\x1b[C")
        eventually(lambda: self.tmux.pane(first + ":").id == window)
        os.write(master, b"\x02\x1b[B")
        eventually(lambda: self.client_session(client) == second)
        os.write(master, b"\x02\x1b[A")
        eventually(lambda: self.client_session(client) == first)
        self.assertEqual(self.tmux.pane(first + ":").id, window)

    def test_detach_reattach_keeps_session_windows_and_panes(self):
        session, content, _ = self.session()
        window = self.tmux.new_window(content.id, "editor")
        self.tmux.split(window, "right")
        _, _, client = self.attach(session)
        windows = self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}")
        panes = self.tmux.run("list-panes", "-s", "-t", session, "-F", "#{pane_id}")
        self.tmux.run("detach-client", "-t", client)
        eventually(lambda: not self.tmux.run("list-clients"))
        self.attach(session)
        self.assertEqual(self.tmux.run("list-windows", "-t", session, "-F", "#{window_id}"), windows)
        self.assertEqual(self.tmux.run("list-panes", "-s", "-t", session, "-F", "#{pane_id}"), panes)
        self.assertEqual(self.tmux.pane(session + ":").window, self.tmux.pane(window).window)

    def test_agent_pane_title_updates_sidebar_with_window_name_fallback(self):
        session, content, sidebar = self.session()
        self.tmux.run('respawn-pane', '-k', '-t', content.id, 'sleep 60')
        self.tmux.run('rename-window', '-t', content.window, 'fallback window')
        self.tmux.run('select-pane', '-t', content.id, '-T', 'π - workmux')
        self.tmux.report_agent_state(content.id, 'working', os.getpid())
        self.attach(session)
        capture = lambda: self.tmux.run('capture-pane', '-p', '-t', sidebar.id)
        eventually(lambda: 'π - workmux' in capture())
        self.assertEqual(self.tmux.attention_windows()[0].name, 'fallback window')
        self.tmux.run('select-pane', '-t', content.id, '-T', 'new ; $x')
        eventually(lambda: 'new ; $x' in capture())
        self.assertEqual(self.tmux.attention_windows()[0].title, 'new ; $x')
        self.tmux.run('select-pane', '-t', content.id, '-T', '')
        eventually(lambda: 'fallback window' in capture())
        self.assertIsNone(self.tmux.attention_windows()[0].title)
        self.assertEqual(self.tmux.pane(content.id).window, content.window)

    def test_sidebar_uses_trimmed_pane_border_text_for_each_agent(self):
        session, first, sidebar = self.session()
        second = self.tmux.split(first.id, 'right')
        titles = {first.id: 'first agent', second: 'second agent'}
        for pane, title in titles.items():
            self.tmux.run('select-pane', '-t', pane, '-T', title)
            self.tmux.report_agent_state(pane, 'working', os.getpid())
        self.tmux.run('set-option', '-g', 'mouse', 'on', ';',
                      'set-option', '-w', '-t', first.window, 'pane-border-status', 'top')
        self.attach(session)

        def agent_labels():
            return {agent.pane: agent.title for window in self.tmux.sidebar_snapshot().activity.windows
                    for agent in window.agents}

        def set_border(fmt):
            self.tmux.run('set-option', '-w', '-t', first.window, 'pane-border-format', fmt)

        self.assertEqual(agent_labels(), titles)  # Stock borders include the index and mouse controls.
        set_border(' \t #[fg=red][#{pane_title}]#[default] \r\n ')
        self.assertEqual(agent_labels(), {pane: f'[{title}]' for pane, title in titles.items()})
        eventually(lambda: all(f':[{title}]' in self.tmux.run('capture-pane', '-p', '-t', sidebar.id)
                               for title in titles.values()))
        set_border(' \t #[fg=red] #[default] \n ')
        self.assertEqual(agent_labels(), titles)
        set_border(' \t [#{pane_title}] ')
        self.tmux.run('set-option', '-w', '-t', first.window, 'pane-border-status', 'off')
        self.assertEqual(agent_labels(), titles)

    def test_idle_team_uses_visible_border_labels_without_reports_and_clears_without_stopping(self):
        session, content, sidebar = self.session()
        launch = 'a' * 32
        self.tmux.run('respawn-pane', '-k', '-t', content.id, 'exec sleep 60 # ' + launch)
        ordinary = self.tmux.run('split-window', '-hdP', '-t', content.id, '-F', '#{pane_id}', 'sleep 60')
        pid = self.tmux.run('display-message', '-p', '-t', content.id, '#{pane_pid}')
        metadata = {'panes': [content.id, '%999998', '%999999'],
                    'team': {'id': 'b' * 32, 'directory': self.temporary.name, 'retain_workers': False}}
        self.tmux.run('set-option', '-w', '-t', content.window, '@workmux-team', json.dumps(metadata), ';',
                      'set-option', '-p', '-t', content.id, '@workmux_team_expected_launch', launch, ';',
                      'set-option', '-p', '-t', content.id, '@workmux_team_registration', f'{launch}:{pid}', ';',
                      'set-option', '-p', '-t', content.id, '@workmux-team-role', 'Lead idle', ';',
                      'select-pane', '-t', content.id, '-T', 'Pane title', ';',
                      'select-pane', '-t', ordinary, '-T', 'Ordinary idle shell', ';',
                      'set-option', '-w', '-t', content.window, 'pane-border-status', 'top', ';',
                      'set-option', '-w', '-t', content.window, 'pane-border-format',
                      ' #[bold]#{E:@workmux-team-role}#[default] ')
        _, _, client = self.attach(session)
        capture = lambda: self.tmux.run('capture-pane', '-p', '-t', sidebar.id)
        eventually(lambda: ':Lead idle' in capture())
        self.assertNotIn('Ordinary idle shell', capture())
        self.assertTrue(any(line.startswith('  ') and ':Lead idle' in line for line in capture().splitlines()))
        self.assertEqual(self.tmux.run('show-options', '-pqv', '-t', content.id, '@workmux-agent'), '')

        def agent():
            [window] = self.tmux.sidebar_snapshot().activity.windows
            self.assertEqual((window.state, window.pane), ('idle', None))
            [row] = window.agents
            self.assertEqual((row.pane, row.state), (content.id, 'idle'))
            return row

        self.assertEqual(agent().title, 'Lead idle')
        self.tmux.run('set-option', '-w', '-t', content.window, 'pane-border-format',
                      '#[bold]border\trole\r\n label#[default]')
        self.assertEqual(agent().title, 'border role   label')
        self.tmux.run('set-option', '-w', '-t', content.window, 'pane-border-status', 'off')
        self.assertEqual(agent().title, 'Pane title')
        self.tmux.select_window(session, content.window, sidebar.id, client, destination_pane=content.id)
        self.assertTrue(self.tmux.pane(content.id).active)
        self.assertEqual(self.tmux.run('show-options', '-wqv', '-t', content.window,
                                       '@workmux-agent-indicator'), '')

        # A bell from the ordinary pane remains a separate native window row.
        self.tmux.run('respawn-pane', '-k', '-t', ordinary, 'exec sh', ';',
                      'select-pane', '-t', ordinary)
        current = self.tmux.new_window(content.id, 'current')
        current_sidebar = next(pane for pane in self.tmux.panes(self.tmux.pane(current).window) if pane.sidebar)
        self.tmux.run('send-keys', '-t', ordinary, "printf '\\a'", 'Enter')
        eventually(lambda: any(window.id == content.window and window.state == 'alert'
                               for window in self.tmux.attention_windows()))
        [alert] = self.tmux.sidebar_snapshot().activity.windows
        self.assertEqual((alert.state, alert.pane, alert.agents[0].state), ('alert', None, 'idle'))
        rows = sidebar_rows(self.tmux.sessions(), [alert])
        self.assertEqual([(row.pane, row.state) for row in rows[1:]], [(content.id, 'idle'), (None, 'alert')])
        current_capture = lambda: self.tmux.run('capture-pane', '-p', '-t', current_sidebar.id)
        eventually(lambda: ':Pane title' in current_capture()
                   and any(line.startswith('▲ ') for line in current_capture().splitlines()))
        self.tmux.select_window(session, content.window, current_sidebar.id, client)
        self.assertEqual(self.tmux.pane(session + ':').id, ordinary)  # Do not infer the idle team pane.
        eventually(lambda: agent().state == 'idle')  # Native clearing keeps the team row.

        before = self.tmux.run('list-panes', '-t', content.window, '-F', '#{pane_id} #{pane_pid}')
        self.assertEqual(self.team_cli(content.id, 'clear').returncode, 0)
        self.assertEqual(self.tmux.run('list-panes', '-t', content.window, '-F', '#{pane_id} #{pane_pid}'), before)
        self.assertEqual(self.tmux.sidebar_snapshot().activity.windows, [])
        eventually(lambda: '✦' not in capture())

    def test_split_agents_keep_own_titles_and_select_each_pane(self):
        session, content, sidebar = self.session()
        self.tmux.run('respawn-pane', '-k', '-t', content.id, 'sleep 60')
        shell = self.tmux.run('split-window', '-h', '-t', content.id, '-P', '-F',
                              '#{pane_id}', 'sleep 60')
        self.tmux.run('select-pane', '-t', content.id, '-T', 'left agent')
        self.tmux.run('select-pane', '-t', shell, '-T', 'bash')
        self.tmux.report_agent_state(content.id, 'working', os.getpid())
        _, _, client = self.attach(session)
        self.tmux.run('select-pane', '-t', shell)
        capture = lambda: self.tmux.run('capture-pane', '-p', '-t', sidebar.id)
        eventually(lambda: 'left agent' in capture())
        self.assertNotIn('bash', capture())
        self.tmux.run('select-pane', '-t', shell, '-T', 'right agent')
        self.tmux.report_agent_state(shell, 'working', os.getpid())
        eventually(lambda: 'left agent' in capture() and 'right agent' in capture())
        windows = self.tmux.attention_windows()
        rows = sidebar_rows(self.tmux.sessions(), windows)
        agent_rows = [row for row in rows if row.pane]
        self.assertEqual({row.pane for row in agent_rows}, {content.id, shell})
        self.assertEqual(len({row.key for row in agent_rows}), 2)
        for row in agent_rows:
            pane_index = self.tmux.run('display-message', '-p', '-t', row.pane, '#{pane_index}')
            window_index = self.tmux.run('display-message', '-p', '-t', row.pane, '#{window_index}')
            self.assertIn(f'{window_index}.{pane_index}:', row.text)
            eventually(lambda: f'{window_index}.{pane_index}:' in capture())
            self.tmux.select_window(session, content.window, sidebar.id, client,
                                 destination_pane=row.pane)
            self.assertEqual(self.tmux.pane(session + ':').id, row.pane)
        original_keys = {row.pane: row.key for row in agent_rows}
        self.tmux.run('set-option', '-w', '-t', content.window, 'pane-base-index', '5')
        renumbered = [row for row in sidebar_rows(self.tmux.sessions(), self.tmux.attention_windows())
                      if row.pane]
        for row in renumbered:
            pane_index = self.tmux.run('display-message', '-p', '-t', row.pane, '#{pane_index}')
            self.assertIn(f'.{pane_index}:', row.text)
            self.assertEqual(row.key, original_keys[row.pane])
        self.tmux.report_agent_state(shell, 'idle')
        eventually(lambda: 'right agent' not in capture() and 'left agent' in capture())
        with self.assertRaisesRegex(WorkmuxError, 'agent pane'):
            self.tmux.select_window(session, content.window, sidebar.id, client,
                                 destination_pane='%999999')

    def test_agent_state_is_reported_before_enable_and_rendered_as_tree(self):
        session, pane = self.native_session()
        self.assertEqual(main(["--socket", self.socket, "agent", "state", "working",
                               "--pane", pane, "--pid", str(os.getpid())]), 0)
        self.tmux.enable(pane)
        window = self.tmux.pane(pane).window
        current = self.tmux.new_window(pane, "current")
        sidebar = next(item for item in self.tmux.panes(self.tmux.pane(current).window) if item.sidebar)
        self.attach(session)
        for value, state, symbol in (("working", "working", "♥"), ("waiting", "attention", "\x1b[31m▲"),
                                     ("completed", "finished", "\x1b[32m▲")):
            self.tmux.report_agent_state(pane, value, os.getpid())
            if value == "completed":
                self.tmux.run("send-keys", "-t", pane, "printf '\\a'", "Enter")
            eventually(lambda: any(symbol in line and "✦" in line for line in
                                   self.tmux.run("capture-pane", "-ep", "-t", sidebar.id).splitlines()),
                       f"sidebar did not show the {state} indicator")
            activity = next(item for item in self.tmux.attention_windows() if item.id == window)
            self.assertEqual(activity.state, state)
            self.assertEqual(activity.pane, pane)
            self.assertEqual(activity.session, session)
        self.tmux.report_agent_state(pane, "idle")
        self.tmux.run("select-window", "-t", window)
        eventually(lambda: not any(line.startswith('▲ ') for line in
                                   self.tmux.run("capture-pane", "-p", "-t", sidebar.id).splitlines()))
        self.assertFalse(any(item.id == window for item in self.tmux.attention_windows()))
        with self.assertRaisesRegex(WorkmuxError, "sidebar"):
            self.tmux.report_agent_state(sidebar.id, "working")

    def test_waiting_remains_visible_in_selected_window_after_native_alert_clear(self):
        session, content, sidebar = self.session()
        self.tmux.report_agent_state(content.id, "waiting", os.getpid())
        self.attach(session)
        capture = lambda: self.tmux.run("capture-pane", "-ep", "-t", sidebar.id)
        current = lambda: next(window for window in self.tmux.attention_windows() if window.id == content.window)
        eventually(lambda: "\x1b[31m▲" in capture())
        self.assertEqual(current().state, "attention")
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", content.id, "#{window_bell_flag}"), "0")
        self.tmux.new_window(content.id, "observer")
        self.tmux.run("send-keys", "-t", content.id, "printf '\\a'", "Enter")
        eventually(lambda: self.tmux.run("display-message", "-p", "-t", content.id, "#{window_bell_flag}") == "1")
        self.tmux.run("select-window", "-t", content.window)
        eventually(lambda: self.tmux.run("display-message", "-p", "-t", content.id, "#{window_bell_flag}") == "0")
        self.assertEqual(current().state, "attention")
        eventually(lambda: "\x1b[31m▲" in capture())
        self.tmux.report_agent_state(content.id, "working", os.getpid())
        eventually(lambda: "♥" in capture())
        self.assertEqual(current().state, "working")

    def test_window_status_prefix_shows_heart_with_existing_formats_and_zero_interval(self):
        session, pane = self.native_session()
        status_format = (' #{?#{&&:#{==:#{@workmux},1},#{@workmux-agent-indicator}},'
                         '#{@workmux-agent-indicator} ,}#I:#W#F ')
        for option, value in (("window-status-format", status_format),
                              ("window-status-current-format", status_format),
                              ("window-status-current-style", "bold"), ("status-interval", "0")):
            self.tmux.run("set-option", "-g", option, value)
        self.tmux.enable(pane)
        original = self.tmux.pane(pane)
        current = self.tmux.new_window(pane, "current")
        _, unmanaged = self.native_session("plain")
        self.tmux.report_agent_state(unmanaged, "working", os.getpid())
        self.tmux.run("set-option", "-w", "-t", self.tmux.pane(unmanaged).window,
                      "@workmux-agent-indicator", "leave-me")
        output = bytearray()
        self.attach(session, output=output)
        # Hide the sidebar to isolate status-line updates.
        self.tmux.run("resize-pane", "-Z", "-t", current)
        self.tmux.report_agent_state(pane, "working", os.getpid())
        self.tmux.report_agent_state(current, "working", os.getpid())
        eventually(lambda: output.count("♥".encode()) >= 2,
                   "status line did not show both hearts with status-interval zero")
        for target in (pane, current):
            for option in ("window-status-format", "window-status-current-format"):
                rendered = self.tmux.run("display-message", "-p", "-t", target, "#{E:" + option + "}")
                self.assertEqual(rendered.split()[0], "♥", repr(rendered))
        self.tmux.run("rename-window", "-t", original.window, "renamed ; literal")
        self.tmux.run("move-window", "-s", original.window, "-t", session + ":9")
        eventually(lambda: self.tmux.run("display-message", "-p", "-t", pane,
                                        "#{E:window-status-format}").lstrip()[2:].startswith("9:renamed ; literal"))
        self.tmux.report_agent_state(pane, "idle")
        self.tmux.report_agent_state(current, "idle")
        eventually(lambda: all(self.tmux.run("display-message", "-p", "-t", target,
                                             "#{@workmux-agent-indicator}") == "" for target in (pane, current)))
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", unmanaged,
                                       "#{@workmux-agent-indicator}"), "leave-me")
        for option, value in (("window-status-format", status_format),
                              ("window-status-current-format", status_format),
                              ("window-status-current-style", "bold"), ("status-interval", "0")):
            self.assertEqual(self.tmux.run("show-options", "-gv", option), value)
        self.assertTrue(self.tmux.pane(current).zoomed)
        self.assertEqual(self.tmux.pane(pane).id, pane)

    def test_window_status_matches_priority_native_alerts_and_clearing(self):
        session, content, _ = self.session()
        working = self.tmux.split(content.id, "right")
        attention = self.tmux.split(working, "down")
        observer = self.tmux.new_window(content.id, "observer")
        self.attach(session)
        indicator = lambda: self.tmux.run("display-message", "-p", "-t", content.id,
                                          "#{@workmux-agent-indicator}")
        self.tmux.run("send-keys", "-t", content.id, "printf '\\a'", "Enter")
        eventually(lambda: indicator() == "◆")
        self.tmux.report_agent_state(content.id, "completed", os.getpid())
        eventually(lambda: indicator() == "✓")
        self.tmux.report_agent_state(working, "working", os.getpid())
        eventually(lambda: indicator() == "♥")
        self.tmux.report_agent_state(attention, "error", os.getpid())
        eventually(lambda: indicator() == "⚠")
        self.tmux.run("select-window", "-t", content.window)
        eventually(lambda: indicator() == "♥")
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", content.id,
                                       "#{window_bell_flag}"), "0")
        self.tmux.report_agent_state(working, "idle")
        eventually(lambda: indicator() == "")
        report = json.loads(self.tmux.run("show-options", "-pqv", "-t", attention, "@workmux-agent"))
        self.assertEqual((report["phase"], report["settlement"]), ("idle", "error"))
        # Reports from exited processes and dead content panes cannot keep a
        # working prefix visible or mask an otherwise unclassified native alert.
        process = subprocess.Popen(["sleep", "30"])
        try:
            self.tmux.report_agent_state(working, "working", process.pid)
            eventually(lambda: indicator() == "♥")
        finally:
            process.terminate()
            process.wait(timeout=3)
        eventually(lambda: indicator() == "")
        self.tmux.report_agent_state(working, "working", os.getpid())
        eventually(lambda: indicator() == "♥")
        self.tmux.run("set-option", "-w", "-t", content.window, "remain-on-exit", "on")
        self.tmux.run("respawn-pane", "-k", "-t", working, "exit 0")
        eventually(lambda: self.tmux.run("display-message", "-p", "-t", working, "#{pane_dead}") == "1")
        eventually(lambda: indicator() == "")
        self.tmux.report_agent_state(content.id, "idle")
        self.tmux.report_agent_state(attention, "idle")
        self.tmux.run("select-window", "-t", self.tmux.pane(observer).window)
        self.tmux.run("send-keys", "-t", content.id, "printf '\\a'", "Enter")
        eventually(lambda: indicator() == "◆")

    def test_window_status_publisher_fails_over_and_reload_resynchronizes(self):
        first, content, leader = self.session("first")
        second, other, follower = self.session("second")
        self.attach(second)
        self.tmux.report_agent_state(other.id, "working", os.getpid())
        indicator = lambda: self.tmux.run("display-message", "-p", "-t", other.id,
                                          "#{@workmux-agent-indicator}")
        eventually(lambda: indicator() == "♥")
        self.assertEqual(self.tmux.activity_snapshot().publisher, leader.id)
        self.tmux.run("set-option", "-w", "-t", content.window, "remain-on-exit", "on")
        self.tmux.run("respawn-pane", "-k", "-t", leader.id, "exit 0")
        eventually(lambda: self.tmux.run("display-message", "-p", "-t", leader.id, "#{pane_dead}") == "1")
        eventually(lambda: self.tmux.activity_snapshot().publisher == follower.id)
        self.tmux.report_agent_state(other.id, "idle")
        eventually(lambda: indicator() == "", "new publisher did not clear the indicator")
        self.tmux.report_agent_state(other.id, "working", os.getpid())
        eventually(lambda: indicator() == "♥", "new publisher did not update the indicator")
        self.assertEqual(self.tmux.reload_sidebars(), 2)
        eventually(lambda: self.tmux.activity_snapshot().publisher == leader.id)
        self.tmux.report_agent_state(other.id, "idle")
        eventually(lambda: indicator() == "")
        self.assertEqual(self.tmux.pane(other.id).id, other.id)

    def test_window_status_rechecks_ownership_and_tolerates_closed_targets(self):
        first, content, leader = self.session("first")
        second, other, follower = self.session("second")
        # Stop automatic publication while retaining live owned pane metadata,
        # so this test can change ownership between a snapshot and its write.
        for sidebar in (leader, follower):
            self.tmux.run("respawn-pane", "-k", "-t", sidebar.id, "sleep 600")
        self.tmux.report_agent_state(other.id, "working", os.getpid())
        self.tmux.run("set-option", "-w", "-t", other.window, "@workmux-agent-indicator", "untouched")
        indicators = WindowIndicators(leader.id)
        indicators.update(self.tmux.activity_snapshot())
        self.tmux.run("set-option", "-t", second, "@workmux", "0")
        indicators.publish(self.tmux)
        self.assertEqual(self.tmux.run("show-options", "-wqv", "-t", other.window,
                                       "@workmux-agent-indicator"), "untouched")
        self.tmux.run("set-option", "-t", second, "@workmux", "1")
        indicators.update(self.tmux.activity_snapshot())
        self.tmux.run("set-option", "-p", "-t", leader.id, "@workmux-sidebar", "0")
        indicators.publish(self.tmux)
        self.assertEqual(self.tmux.run("show-options", "-wqv", "-t", other.window,
                                       "@workmux-agent-indicator"), "untouched")
        self.tmux.run("set-option", "-p", "-t", leader.id, "@workmux-sidebar", "1")
        indicators.update(self.tmux.activity_snapshot())
        self.tmux.run("kill-window", "-t", other.window)
        indicators.publish(self.tmux)  # Missing target is best-effort decoration.
        self.assertEqual(self.tmux.pane(content.id).session, first)

    def test_mouse_click_native_alert_row_focuses_window_and_clears_alert(self):
        session, content, _ = self.session()
        current = self.tmux.new_window(content.id, "current")
        sidebar = next(item for item in self.tmux.panes(self.tmux.pane(current).window) if item.sidebar)
        master, _, _ = self.attach(session)
        self.tmux.run("send-keys", "-t", content.id, "printf '\\a'", "Enter")
        eventually(lambda: any(window.id == content.window and window.state == "alert"
                               for window in self.tmux.attention_windows()))
        eventually(lambda: any(line.startswith("▲ └ ") for line in
                               self.tmux.run("capture-pane", "-p", "-t", sidebar.id).splitlines()))
        # Child of the first session: pane row 2, plus the top status line.
        os.write(master, b"\x1b[<0;3;4M\x1b[<0;3;4m")
        eventually(lambda: self.tmux.pane(session + ":").id == content.id)
        eventually(lambda: not any(window.id == content.window for window in self.tmux.attention_windows()))

    def test_bell_from_previous_session_uses_the_gutter(self):
        first, content, _ = self.session("first")
        second, _, sidebar = self.session("second")
        _, _, client = self.attach(first)
        self.tmux.run("switch-client", "-c", client, "-t", second)
        eventually(lambda: self.client_session(client) == second)
        self.tmux.run("send-keys", "-t", content.id, "printf '\\a'", "Enter")
        eventually(lambda: any(window.id == content.window and window.state == "alert"
                               for window in self.tmux.attention_windows()))
        eventually(lambda: any(line.startswith("▲ └ ") for line in
                               self.tmux.run("capture-pane", "-p", "-t", sidebar.id).splitlines()),
                   "native alert did not appear in the gutter of the inactive session")

    def test_mouse_click_agent_alert_clears_finished_and_attention_rows(self):
        session, content, original_sidebar = self.session()
        current = self.tmux.new_window(content.id, "current")
        window = self.tmux.pane(current).window
        sidebar = next(item for item in self.tmux.panes(window) if item.sidebar)
        master, _, _ = self.attach(session)
        for settlement, color in (("error", 31), ("completed", 32)):
            with self.subTest(settlement=settlement):
                self.tmux.run("select-window", "-t", window)
                self.tmux.report_agent_state(content.id, settlement, os.getpid())
                self.tmux.run("send-keys", "-t", content.id, "printf '\\a'", "Enter")
                eventually(lambda: f"\x1b[{color}m▲" in
                           self.tmux.run("capture-pane", "-ep", "-t", sidebar.id))
                os.write(master, b"\x1b[<0;3;4M\x1b[<0;3;4m")
                eventually(lambda: self.tmux.pane(session + ":").id == content.id)
                eventually(lambda: not any(window.id == content.window for window in self.tmux.attention_windows()))
                eventually(lambda: not pane_contains_any(self.tmux, original_sidebar.id, ("▲",)))
                report = json.loads(self.tmux.run("show-options", "-pqv", "-t", content.id, "@workmux-agent"))
                # Clearing native alerts does not mutate the retained settlement fact.
                self.assertEqual((report["phase"], report["settlement"]), ("idle", settlement))
        self.tmux.report_agent_state(content.id, "working", os.getpid())
        eventually(lambda: pane_contains_any(self.tmux, original_sidebar.id, ("♥",)))
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", content.id, "#{window_bell_flag}"), "0")

    def test_mouse_click_agent_row_switches_session_and_focuses_attention_pane(self):
        first, _, sidebar = self.session("first")
        second, original, _ = self.session("second")
        working = self.tmux.new_window(original.id, "review")
        attention = self.tmux.split(working, "right")
        target = self.tmux.pane(working).window
        self.tmux.report_agent_state(working, "working", os.getpid())
        self.tmux.report_agent_state(attention, "waiting", os.getpid())
        self.tmux.new_window(working, "unrelated")
        self.tmux.run("set-option", "-s", "focus-events", "on")
        master, _, client = self.attach(first)
        self.tmux.run("send-keys", "-t", attention, "printf '\\a'", "Enter")
        eventually(lambda: any(line.startswith('▲ ') and '✦' in line for line in
                               self.tmux.run("capture-pane", "-p", "-t", sidebar.id).splitlines()))
        # First session, second session, then its child: global terminal row 5.
        os.write(master, b"\x1b[<0;3;5M\x1b[<0;3;5m")
        eventually(lambda: self.client_session(client) == second)
        eventually(lambda: self.tmux.pane(second + ":").id == attention)
        self.assertEqual(self.tmux.pane(second + ":").window, target)
        self.assertEqual(next(window.state for window in self.tmux.attention_windows() if window.id == target), "attention")
        self.assertEqual(self.tmux.run("display-message", "-p", "-t", attention, "#{window_bell_flag}"), "0")

    def test_keyboard_navigation_selects_child_row(self):
        first, content, sidebar = self.session("first")
        second, original, _ = self.session("second")
        target = self.tmux.new_window(original.id, "build")
        self.tmux.report_agent_state(target, "working", os.getpid())
        self.attach(first)
        self.tmux.toggle_sidebar(content.id)
        eventually(lambda: pane_contains_any(self.tmux, sidebar.id, ("♥",)))
        self.tmux.run("send-keys", "-t", sidebar.id, "Down", "Down", "Enter")
        eventually(lambda: self.tmux.pane(target).active)
        self.assertEqual(self.tmux.pane(second + ":").id, target)

    def test_agent_row_target_survives_window_rename_and_reindex(self):
        session, original, _ = self.session()
        target = self.tmux.new_window(original.id, "before")
        window = self.tmux.pane(target).window
        self.tmux.report_agent_state(target, "working", os.getpid())
        self.tmux.run("rename-window", "-t", window, "after rename")
        self.tmux.run("move-window", "-s", window, "-t", session + ":9")
        self.tmux.run("select-window", "-t", original.window)
        self.attach(session)
        self.tmux.select_window(session, window, original.id)
        self.assertEqual(self.tmux.pane(session + ":").id, target)
        activity = next(item for item in self.tmux.attention_windows() if item.id == window)
        self.assertEqual(activity.index, 9)
        self.assertEqual(activity.name, "after rename")

    def test_selecting_stale_or_wrong_session_window_does_not_switch_client(self):
        first, content, _ = self.session("first")
        second, other, _ = self.session("second")
        self.attach(first)
        with self.assertRaises(WorkmuxError):
            self.tmux.select_window(first, other.window, content.id)
        self.assertEqual(self.tmux.pane(first + ":").id, content.id)
        stale = self.tmux.new_window(other.id, "stale")
        window = self.tmux.pane(stale).window
        self.tmux.run("kill-window", "-t", window)
        with self.assertRaises(WorkmuxError):
            self.tmux.select_window(second, window, content.id)
        self.assertEqual(self.tmux.pane(first + ":").id, content.id)

    def test_agent_process_exit_removes_stale_working_state(self):
        _, content, _ = self.session()
        process = subprocess.Popen(["sleep", "30"])
        try:
            self.tmux.report_agent_state(content.id, "working", process.pid)
            self.assertTrue(any(window.id == content.window for window in self.tmux.attention_windows()))
            process.terminate()
            process.wait(timeout=3)
            self.assertFalse(any(window.id == content.window for window in self.tmux.attention_windows()))
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()

    def test_window_selection_without_attached_client_has_clear_error(self):
        session, content, _ = self.session()
        with self.assertRaisesRegex(WorkmuxError, "exactly one attached client"):
            self.tmux.select_window(session, content.window, content.id)

    def test_selection_without_attached_client_has_clear_error(self):
        session, _, sidebar = self.session()
        with self.assertRaisesRegex(WorkmuxError, "exactly one attached client"):
            self.tmux.select_session(session, sidebar.id)

    def test_empty_server_is_normal(self):
        self.assertEqual(self.tmux.sessions(), [])
