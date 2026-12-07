"""Retile races against real pane changes, using only private tmux servers."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from workmux.core import Tmux, WorkmuxError


@unittest.skipUnless(shutil.which("tmux"), "tmux is required for integration tests")
class RetileRaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="workmux-retile-test-")
        self.addCleanup(temporary.cleanup)
        environment = patch.dict(os.environ, HOME=temporary.name,
                                 XDG_CONFIG_HOME=str(Path(temporary.name) / ".config"),
                                 ENV=os.devnull, BASH_ENV=os.devnull, SHELL="/bin/sh")
        environment.start()
        self.addCleanup(environment.stop)
        self.tmux = Tmux(socket=str(Path(temporary.name) / "private socket"))
        self.addCleanup(self.tmux.run, "kill-server", missing_ok=True)
        self.content = self.tmux.run(
            "new-session", "-d", "-s", "retile-race", "-x", "120", "-y", "40",
            "-P", "-F", "#{pane_id}", "sleep 60",
        )
        pane = self.tmux.pane(self.content)
        self.window = pane.window
        self.session = pane.session
        self.tmux.run("set-option", "-t", self.session, "@workmux", "1")
        self.tmux.run("set-option", "-t", self.session, "@workmux-dir", temporary.name)
        # Ownership metadata suffices; no real sidebar or agent process is needed.
        self.sidebar = self.tmux.run(
            "split-window", "-hbf", "-d", "-l", "36", "-t", self.content,
            "-P", "-F", "#{pane_id}", "sleep 60",
        )
        self.tmux.run("set-option", "-p", "-t", self.sidebar, "@workmux-sidebar", "1")
        self.tmux.run("select-pane", "-t", self.content)

    def reserve_pane(self):
        return self.tmux.run("new-window", "-d", "-t", self.session + ":",
                             "-P", "-F", "#{pane_id}", "sleep 60")

    def geometry(self):
        return {fields[0]: list(map(int, fields[1:])) for fields in map(str.split,
                self.tmux.run("list-panes", "-t", self.window, "-F",
                              "#{pane_id} #{pane_left} #{pane_top} #{pane_width} #{pane_height}").splitlines())}

    def pane_processes(self):
        return dict(line.split() for line in self.tmux.run(
            "list-panes", "-a", "-F", "#{pane_id} #{pane_pid}",
        ).splitlines())

    def test_join_race_rebuilds_after_partial_mirrored_swaps(self):
        self.check_join_race(saved_order=False)

    def test_join_race_preserves_saved_order_after_partial_mirrored_swaps(self):
        self.check_join_race(saved_order=True)

    def test_retry_filters_closed_panes_and_refreshes_size_and_focus(self):
        self.check_join_race(saved_order=False, topology_changes=True)

    def check_join_race(self, *, saved_order, topology_changes=False):
        right = self.tmux.run("split-window", "-h", "-d", "-t", self.content,
                              "-P", "-F", "#{pane_id}", "sleep 60")
        if saved_order:
            self.tmux.run("set-option", "-w", "-t", self.window, "@workmux-pane-order",
                          " ".join([self.content, right]))
        joined = self.reserve_pane()
        self.tmux.run("select-pane", "-t", right)
        processes = self.pane_processes()
        original_run = self.tmux.run
        attempts = []
        rejections = []
        order_after_rejection = []
        delays = []

        def race(*args, **kwargs):
            if "select-layout" in args:
                attempts.append(args)
                if len(attempts) == 1:
                    # Native team/window movement can join a pane after the
                    # layout snapshot but before the layout command is applied.
                    original_run("join-pane", "-d", "-v", "-s", joined, "-t", right)
                    try:
                        return original_run(*args, **kwargs)
                    except WorkmuxError as error:
                        rejections.append(str(error))
                        order_after_rejection.extend(original_run(
                            "list-panes", "-t", self.window, "-F", "#{pane_id}",
                        ).splitlines())
                        raise
            return original_run(*args, **kwargs)

        def during_delay(seconds):
            delays.append(seconds)
            if topology_changes:
                original_run("kill-pane", "-t", right)
                original_run("resize-window", "-t", self.window, "-x", "140", "-y", "44")
                original_run("select-pane", "-t", joined)

        with patch.object(self.tmux, "run", side_effect=race), \
                patch("workmux.core.time.sleep", side_effect=during_delay):
            self.tmux.retile(self.content, "main-vertical-mirrored")

        self.assertEqual(len(attempts), 2)
        self.assertRegex(rejections[0], r"^have 4 panes but need 3: ")
        self.assertIn("swap-pane", attempts[0])
        # The failed queue already changed the pane-list order. Replaying its
        # snapshot/swaps would put the sidebar or the main content in wrong cells.
        self.assertEqual(order_after_rejection, [self.sidebar, right, self.content, joined])
        self.assertEqual(delays, [0.05])
        expected_order = [self.content, right, joined]
        expected_geometry = {
            self.sidebar: [0, 0, 36, 40], self.content: [40, 0, 80, 40],
            right: [37, 0, 2, 19], joined: [37, 20, 2, 20],
        }
        if topology_changes:
            expected_order.remove(right)
            del processes[right]
            expected_geometry = {
                self.sidebar: [0, 0, 36, 44], self.content: [60, 0, 80, 44],
                joined: [37, 0, 22, 44],
            }
        self.assertEqual(self.geometry(), expected_geometry)
        self.assertTrue(self.tmux.pane(joined if topology_changes else right).active)
        self.assertEqual(self.pane_processes(), processes)
        self.assertEqual(self.tmux.run("show-options", "-wqv", "-t", self.window,
                                       "@workmux-pane-order").split(), expected_order)
        self.assertEqual(self.tmux.run("show-options", "-wqv", "-t", self.window,
                                       "@workmux-layout"), "main-vertical-mirrored")

    def test_two_pane_race_reloads_topology_after_retry_delay(self):
        joined = self.reserve_pane()
        transient = self.reserve_pane()
        processes = self.pane_processes()
        original_run = self.tmux.run
        attempts = []
        rejections = []
        delays = []

        def race(*args, **kwargs):
            if "select-layout" in args:
                attempts.append(args)
                if len(attempts) == 1:
                    for pane in (joined, transient):
                        original_run("join-pane", "-d", "-v", "-s", pane, "-t", self.content)
                    try:
                        return original_run(*args, **kwargs)
                    except WorkmuxError as error:
                        rejections.append(str(error))
                        raise
            return original_run(*args, **kwargs)

        def during_delay(seconds):
            delays.append(seconds)
            # Mutating during the retry wait proves that the next snapshot is
            # collected after the delay, rather than saved before sleeping.
            original_run("kill-pane", "-t", transient)

        with patch.object(self.tmux, "run", side_effect=race), \
                patch("workmux.core.time.sleep", side_effect=during_delay):
            self.tmux.retile(self.content, "even-vertical")

        self.assertEqual(len(attempts), 2)
        self.assertRegex(rejections[0], r"^have 4 panes but need 2: ")
        self.assertEqual(delays, [0.05])
        geometry = self.geometry()
        self.assertEqual(set(geometry), {self.sidebar, self.content, joined})
        self.assertEqual(geometry[self.sidebar], [0, 0, 36, 40])
        self.assertEqual(geometry[self.content], [37, 0, 83, 19])
        self.assertEqual(geometry[joined], [37, 20, 83, 20])
        self.assertTrue(self.tmux.pane(self.content).active)
        del processes[transient]
        self.assertEqual(self.pane_processes(), processes)
        self.assertEqual(self.tmux.run("show-options", "-wqv", "-t", self.window,
                                       "@workmux-pane-order").split(),
                         [self.content, joined])


if __name__ == "__main__":
    unittest.main()
