"""Publisher lease, process-incarnation and mutation-order contracts."""

import io
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from workmux.activity_publish import (OWNER, REPORT, Owner, Process,
                                     manual_state, process_identity, publish, read_report)
from workmux.activity_model import read_activity
from workmux.cli import main
from workmux.core import Tmux, WorkmuxError


class ReportLeaseTests(unittest.TestCase):
    binding = {"pid": 20, "birth": 200, "leader": 10, "leader_birth": 100}

    def identity(self, pid):
        return {10: Process(100, 10), 20: Process(200, 10)}.get(pid)

    def report(self, **changes):
        return json.dumps({"phase": "working", "settlement": None, "updated": 100,
                           "publisher": self.binding, **changes})

    def test_exact_lease_boundary_and_fresh_recovery(self):
        with patch("workmux.activity_publish.process_identity", side_effect=self.identity):
            for phase in ("working", "waiting"):
                for age, expected in ((0, "current"), (44.999, "current"), (45, "stale"), (1000, "stale")):
                    with self.subTest(phase=phase, age=age):
                        result = read_report(self.report(phase=phase), "10", now=100 + age)
                        self.assertEqual(result["health"], expected)
                        self.assertEqual(result["phase"], phase)
                self.assertEqual(read_report(self.report(phase=phase, updated=1000), "10", now=1000)["health"],
                                 "current")

    def test_settlement_has_no_lease_and_manual_reports_never_expire(self):
        with patch("workmux.activity_publish.process_identity", side_effect=self.identity):
            for settlement in ("completed", "error", "interrupted"):
                self.assertEqual(read_report(self.report(phase="idle", settlement=settlement), "10", now=10**9),
                                 {"phase": "idle", "settlement": settlement, "health": "current", "roots": ()})
            self.assertEqual(read_report('{"phase":"waiting","settlement":null}', "10", now=10**9)["health"],
                             "manual")

    def test_dead_reused_and_respawned_processes_are_not_valid_reports(self):
        identities = ({10: Process(100, 10)},
                      {10: Process(100, 10), 20: Process(201, 10)},
                      {10: Process(101, 10), 20: Process(200, 10)},
                      {10: Process(100, 10), 20: Process(200, 11)})
        for mapping in identities:
            with self.subTest(mapping=mapping), \
                    patch("workmux.activity_publish.process_identity", side_effect=mapping.get):
                self.assertIsNone(read_report(self.report(), "10", now=100))
        with patch("workmux.activity_publish.process_identity", side_effect=self.identity):
            self.assertIsNone(read_report(self.report(), "11", now=100))

    def test_native_process_results_are_cached_per_snapshot(self):
        with patch("workmux.activity_publish.process_identity", side_effect=self.identity) as identity:
            cache = {}
            for _ in range(10):
                self.assertIsNotNone(read_report(self.report(), "10", now=100, processes=cache))
            self.assertEqual(identity.call_count, 2)

    def test_bad_values_are_ignored_and_future_active_timestamp_is_not_live(self):
        invalid = ("", "null", "[]", "{}", '{"phase":"working"}',
                   '{"phase":"unknown","settlement":null}',
                   '{"phase":"working","settlement":"completed"}',
                   self.report(updated=True), self.report(updated=-1), self.report(updated=float("inf")),
                   self.report(publisher={"pid": True}), self.report(publisher=[]))
        with patch("workmux.activity_publish.process_identity", side_effect=self.identity):
            for raw in invalid:
                with self.subTest(raw=raw):
                    self.assertIsNone(read_report(raw, "10", now=100))
            self.assertEqual(read_report(self.report(updated=101), "10", now=100)["health"], "stale")

    def test_manual_pid_is_bound_to_its_incarnation(self):
        raw = json.dumps({"phase": "working", "settlement": None, "pid": 20, "birth": 200,
                          "roots": ["/one", "relative", "/one", None, "/two"]})
        with patch("workmux.activity_publish.process_identity", side_effect=self.identity):
            self.assertEqual(read_report(raw, "10")["roots"], ("/one", None, "/two"))
        with patch("workmux.activity_publish.process_identity", return_value=Process(201, 10)):
            self.assertIsNone(read_report(raw, "10"))

    def row(self, session="$0", *, team=False, flags="", context=65):
        launch = "a" * 32
        metadata = json.dumps({"panes": ["%1", "%2", "%3"], "team": {
            "id": "b" * 32, "directory": "/unused", "retain_workers": False}}) if team else ""
        return "\t".join((metadata, "10", launch if team else "", launch + ":20" if team else "",
                          "1" if team else "", json.dumps({"launch": launch, "pid": 20, "percent": context}),
                          session, "@0", "0", flags, "%1", "", "0", self.report(), "0", "title", "", "work"))

    def test_linked_locations_share_one_clock_at_exact_lease_boundary(self):
        rows = self.row() + "\n" + self.row("$1")
        with patch("workmux.activity_publish.process_identity", side_effect=self.identity) as identity, \
                patch("time.monotonic", side_effect=(144.999, 145)) as clock:
            current, stale = read_activity(rows), read_activity(rows)
        self.assertEqual(clock.call_count, 2)
        self.assertEqual(identity.call_count, 4)  # Two native identities per complete snapshot, not location.
        self.assertEqual([(a.session, a.report.health, a.state) for a in current.agents],
                         [("$0", "current", "working"), ("$1", "current", "working")])
        self.assertEqual([(a.session, a.report.health, a.state) for a in stale.agents],
                         [("$0", "stale", None), ("$1", "stale", None)])

    def test_expired_report_keeps_live_team_context_without_masking_native_alert(self):
        with patch("workmux.activity_publish.process_identity", side_effect=self.identity), \
                patch("workmux.teams._Slot.pid", return_value=20), patch("time.monotonic", return_value=145):
            result = read_activity(self.row(team=True, flags="!"))
        [agent], [alert], [window] = result.agents, result.alerts, result.windows
        self.assertEqual((agent.role, agent.team_context, agent.report.health, agent.state),
                         ("lead", 65, "stale", "idle"))
        self.assertTrue(alert.visible)
        self.assertEqual(window.state, "alert")
        self.assertEqual(window.agents, (agent,))

    def test_malformed_deep_json_and_absurd_numbers_fail_closed(self):
        deep = '[' * 2000 + '0' + ']' * 2000
        invalid = [deep, self.report(updated=10**400),
                   self.report(publisher={**self.binding, "pid": 2**31}),
                   self.report(publisher={**self.binding, "birth": 2**128}),
                   json.dumps({"phase": "working", "settlement": None, "pid": 2**31, "birth": 200})]
        with patch("workmux.activity_publish.process_identity", side_effect=self.identity):
            for raw in invalid:
                with self.subTest(raw=raw[:100]):
                    self.assertIsNone(read_report(raw, "10", now=100))
            self.assertIsNone(read_report(self.report(), "1" * 5000, now=100))
            self.assertIsNone(read_report(self.report(), "10", now=10**400))
        owner = Owner(100, "a" * 32, 3, 20, 200, 10, 100)
        for raw in (owner.encode().replace("100:", str(2**128) + ":", 1),
                    owner.encode().replace(":20:", ":2147483648:"),
                    owner.encode().replace(":3:", ":" + "9" * 5000 + ":")):
            with self.subTest(raw=raw[:100]), self.assertRaises(WorkmuxError):
                Owner.decode(raw)
        with patch("workmux.activity_publish.sys.platform", "darwin"), \
                patch("workmux.activity_publish._darwin_reader") as native:
            self.assertIsNone(process_identity(2**31))
            self.assertIsNone(process_identity(10**400))
            native.assert_not_called()

    def test_darwin_native_reader_is_loaded_once(self):
        from workmux.activity_publish import _darwin_reader
        _darwin_reader.cache_clear()
        self.addCleanup(_darwin_reader.cache_clear)
        with patch("workmux.activity_publish.ctypes.CDLL") as library:
            first = _darwin_reader()
            self.assertIs(_darwin_reader(), first)
            library.assert_called_once_with("/usr/lib/libproc.dylib", use_errno=True)

    def test_owner_token_round_trip_and_rejects_format_injection(self):
        owner = Owner(100, "a" * 32, 3, 20, 200, 10, 100)
        self.assertEqual(Owner.decode(owner.encode()), owner)
        self.assertIsNone(Owner.decode(""))
        for raw in ("broken", owner.encode() + "#{pid}", owner.encode().replace(":3:", ":0:")):
            with self.subTest(raw=raw), self.assertRaises(WorkmuxError):
                Owner.decode(raw)


@unittest.skipUnless(shutil.which("tmux") and sys.platform in ("linux", "darwin"),
                     "tmux and native process identity required")
class PublisherIntegrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="workmux-publisher-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        environment = dict(os.environ, HOME=directory.name, XDG_CONFIG_HOME=str(self.path / ".config"),
                           XDG_RUNTIME_DIR=directory.name, TMUX_TMPDIR=directory.name,
                           ENV=os.devnull, BASH_ENV=os.devnull)
        environment.pop("TMUX", None)
        environment.pop("TMUX_PANE", None)
        change = patch.dict(os.environ, environment, clear=True)
        change.start()
        self.addCleanup(change.stop)
        self.tmux = Tmux(socket=str(self.path / "socket '$; spaces"), start_server=False)
        # Only this explicit fixture creation is allowed to start the server.
        starter = Tmux(socket=self.tmux.socket)
        self.pane = starter.run("new-session", "-ds", "fixture", "-P", "-F", "#{pane_id}", "exec sleep 120")
        self.addCleanup(self.tmux.run, "kill-server", missing_ok=True)
        self.server, self.pid = map(int, self.tmux.run("display-message", "-p", "-t", self.pane,
                                                      "#{pid}\t#{pane_pid}").split("\t"))

    def send(self, value="working", *, epoch=100, seq=1, instance="a" * 32, **changes):
        options = {"server_pid": self.server, "pid": self.pid, "instance": instance,
                   "epoch": epoch, "seq": seq, **changes}
        publish(self.tmux, self.pane, value, **options)

    def raw(self):
        return self.tmux.run("show-option", "-pqv", "-t", self.pane, REPORT)

    def owner(self):
        return self.tmux.run("show-option", "-pqv", "-t", self.pane, OWNER)

    def test_complete_values_and_renewal_do_not_require_prior_state(self):
        for index, value in enumerate(("completed", "working", "waiting", "error", "idle", "interrupted"), 1):
            with self.subTest(value=value):
                self.send(value, seq=index)
                report = json.loads(self.raw())
                self.assertEqual(report["phase"], value if value in ("working", "waiting", "idle") else "idle")
                self.assertEqual(report["settlement"], value if value in ("completed", "error", "interrupted") else None)
                self.assertEqual(Owner.decode(self.owner()).seq, index)
        self.send("working", seq=7)
        before = json.loads(self.raw())["updated"]
        self.send("working", seq=20)
        self.assertGreaterEqual(json.loads(self.raw())["updated"], before)

    def test_newer_owner_wins_late_claim_write_and_exit(self):
        self.send(epoch=200, instance="b" * 32)
        before = self.raw(), self.owner()
        for value in ("working", "waiting", "completed", "exit"):
            with self.subTest(value=value), self.assertRaises(WorkmuxError):
                self.send(value, epoch=100, seq=999)
            self.assertEqual((self.raw(), self.owner()), before)
        with self.assertRaises(WorkmuxError):
            self.send(epoch=200, instance="c" * 32)
        self.send("waiting", epoch=300, instance="c" * 32)
        self.assertEqual(json.loads(self.raw())["phase"], "waiting")

    def test_sequences_and_release_high_water_reject_delayed_claims(self):
        self.send(seq=3)
        for seq in (1, 2, 3):
            with self.subTest(seq=seq), self.assertRaises(WorkmuxError):
                self.send("completed", seq=seq)
        self.send("exit", seq=4)
        self.assertEqual(self.raw(), "")
        self.assertTrue(Owner.decode(self.owner()).released)
        for epoch, instance in ((99, "b" * 32), (100, "b" * 32), (100, "a" * 32)):
            with self.subTest(epoch=epoch, instance=instance), self.assertRaises(WorkmuxError):
                self.send(epoch=epoch, instance=instance, seq=99)
        self.send(epoch=101, instance="b" * 32)
        self.assertTrue(self.raw())

    def test_manual_reports_cannot_take_or_clear_live_even_expired_ownership(self):
        self.send()
        data = json.loads(self.raw())
        data["updated"] = 0
        self.tmux.run("set-option", "-p", "-t", self.pane, REPORT, json.dumps(data))
        before = self.raw(), self.owner()
        for value in ("working", "idle", "completed"):
            with self.subTest(value=value), self.assertRaisesRegex(WorkmuxError, "live publisher"):
                manual_state(self.tmux, self.pane, value)
            self.assertEqual((self.raw(), self.owner()), before)
        self.send("exit", seq=2)
        manual_state(self.tmux, self.pane, "completed", root=str(self.path / "literal '$; root"))
        self.assertEqual(read_report(self.raw(), str(self.pid))["health"], "manual")
        self.assertTrue(Owner.decode(self.owner()).released)
        manual_state(self.tmux, self.pane, "idle")
        self.assertEqual(self.raw(), "")

    def test_cas_rechecks_owner_inside_tmux_before_mutation(self):
        original = self.tmux.read
        raced = False

        def read(*args, **kwargs):
            nonlocal raced
            if args[0] == "if-shell" and not raced:
                raced = True
                self.send("waiting", epoch=200, instance="b" * 32)
            return original(*args, **kwargs)

        with patch.object(self.tmux, "read", side_effect=read), self.assertRaisesRegex(WorkmuxError, "ownership changed"):
            self.send()
        self.assertEqual(json.loads(self.raw())["phase"], "waiting")
        self.assertEqual(Owner.decode(self.owner()).epoch, 200)

    def test_changed_native_incarnation_between_validation_and_precas_is_rejected(self):
        actual = process_identity
        for changed_at, label in ((4, "publisher"), (5, "pane leader"), (6, "server")):
            calls = 0

            def identity(pid):
                nonlocal calls
                calls += 1
                result = actual(pid)
                return Process(result.birth + 1, result.session) if calls == changed_at else result

            with self.subTest(identity=label), \
                    patch("workmux.activity_publish.process_identity", side_effect=identity), \
                    patch.object(self.tmux, "read", wraps=self.tmux.read) as read, \
                    self.assertRaisesRegex(WorkmuxError, "incarnation changed"):
                self.send()
            self.assertEqual(read.call_count, 1)  # Only the preflight read; no mutation was submitted.
            self.assertEqual(self.raw(), "")
            self.assertEqual(self.owner(), "")

    def test_cas_rechecks_content_target_before_mutation(self):
        original = self.tmux.read

        def read(*args, **kwargs):
            if args[0] == "if-shell":
                self.tmux.run("set-option", "-p", "-t", self.pane, "@workmux-sidebar", "1")
            return original(*args, **kwargs)

        with patch.object(self.tmux, "read", side_effect=read), self.assertRaises(WorkmuxError):
            self.send()
        self.assertEqual(self.raw(), "")
        self.assertEqual(self.owner(), "")

    def test_cas_rechecks_respawn_before_mutation(self):
        original = self.tmux.read

        def read(*args, **kwargs):
            if args[0] == "if-shell":
                self.tmux.run("respawn-pane", "-k", "-t", self.pane, "exec sleep 120")
            return original(*args, **kwargs)

        with patch.object(self.tmux, "read", side_effect=read), self.assertRaises(WorkmuxError):
            self.send()
        self.assertEqual(self.raw(), "")
        self.assertEqual(self.owner(), "")

    def test_manual_cas_cannot_clear_a_publisher_that_claims_after_its_read(self):
        original = self.tmux.read
        raced = False

        def read(*args, **kwargs):
            nonlocal raced
            if args[0] == "if-shell" and not raced:
                raced = True
                self.send()
            return original(*args, **kwargs)

        with patch.object(self.tmux, "read", side_effect=read), self.assertRaises(WorkmuxError):
            manual_state(self.tmux, self.pane, "idle")
        self.assertEqual(json.loads(self.raw())["phase"], "working")

    def test_manual_cannot_treat_inaccessible_live_process_as_dead(self):
        self.send()
        with patch("workmux.activity_publish.process_identity", return_value=None), \
                patch("workmux.activity_publish.os.kill", side_effect=PermissionError), \
                self.assertRaisesRegex(WorkmuxError, "live publisher"):
            manual_state(self.tmux, self.pane, "idle")

    def test_server_birth_newer_than_publisher_rejects_reused_server_pid(self):
        actual = process_identity

        def identity(pid):
            result = actual(pid)
            if pid == self.server:
                return Process(actual(self.pid).birth + 1, result.session)
            return result

        with patch("workmux.activity_publish.process_identity", side_effect=identity), self.assertRaises(WorkmuxError):
            self.send()
        self.assertEqual(self.raw(), "")

    def test_respawn_invalidates_report_and_obsolete_publisher(self):
        self.send()
        old_pid = self.pid
        self.tmux.run("respawn-pane", "-k", "-t", self.pane, "exec sleep 120")
        new_pid = self.tmux.run("display-message", "-p", "-t", self.pane, "#{pane_pid}")
        self.assertNotEqual(str(old_pid), new_pid)
        self.assertIsNone(read_report(self.raw(), new_pid))
        with self.assertRaises(WorkmuxError):
            self.send("exit", seq=2)
        # Dead ownership does not prevent an explicit unleased manual report.
        manual_state(self.tmux, self.pane, "waiting")
        self.assertEqual(read_report(self.raw(), new_pid)["health"], "manual")

    def test_absurd_private_numbers_are_rejected_before_tmux(self):
        for changes in ({"pid": 2**31}, {"server_pid": 2**31}, {"epoch": 2**127}, {"seq": 2**127}):
            with self.subTest(changes=changes), patch.object(self.tmux, "read") as read, \
                    self.assertRaises(WorkmuxError):
                self.send(**changes)
            read.assert_not_called()
        with patch.object(self.tmux, "read") as read, self.assertRaises(WorkmuxError):
            manual_state(self.tmux, self.pane, "working", 2**31)
        read.assert_not_called()

    def test_wrong_server_or_unrelated_process_and_sidebar_are_rejected(self):
        for changes in ({"server_pid": self.server + 1}, {"pid": os.getpid()}, {"pid": 2**30}):
            with self.subTest(changes=changes), self.assertRaises(WorkmuxError):
                self.send(**changes)
        self.tmux.run("set-option", "-p", "-t", self.pane, "@workmux-sidebar", "1")
        with self.assertRaises(WorkmuxError):
            self.send()
        self.assertEqual(self.raw(), "")

    def test_cli_acknowledges_only_applied_commands_and_never_starts_missing_server(self):
        args = ["--socket", self.tmux.socket, "agent", "publish", "working", "--pane", self.pane,
                "--server-pid", str(self.server), "--pid", str(self.pid), "--instance", "a" * 32,
                "--epoch", "100", "--seq", "1"]
        with patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(main(args), 0)
            self.assertEqual(output.getvalue(), "accepted\n")
        with patch("sys.stdout", new_callable=io.StringIO) as output, \
                patch("sys.stderr", new_callable=io.StringIO) as errors:
            self.assertNotEqual(main(args), 0)
            self.assertEqual(output.getvalue(), "")
            self.assertTrue(errors.getvalue().startswith("workmux:"))
        missing = str(self.path / "missing")
        args[1] = missing
        with patch("sys.stderr", new_callable=io.StringIO):
            self.assertNotEqual(main(args), 0)
        self.assertFalse(Path(missing).exists())

    def test_server_replacement_at_same_socket_rejects_old_target_identity(self):
        self.send()
        self.tmux.run("kill-server")
        deadline = time.monotonic() + 2
        while process_identity(self.server) is not None:
            self.assertLess(time.monotonic(), deadline, "old server did not exit")
            time.sleep(0.01)
        starter = Tmux(socket=self.tmux.socket)
        self.pane = starter.run("new-session", "-ds", "replacement", "-P", "-F", "#{pane_id}", "exec sleep 120")
        with self.assertRaises(WorkmuxError):
            self.send()
        self.assertEqual(self.raw(), "")


if __name__ == "__main__":
    unittest.main()
