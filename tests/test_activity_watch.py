import errno
import os
import select
import tempfile
import unittest
from unittest.mock import patch

from workmux.activity import encode_snapshot
from workmux.activity_watch import ActivityWriter, watch_agent
from workmux.core import Tmux, WorkmuxError


EMPTY = {"version": 1, "has_native_alerts": False, "agents": []}
ACTIVE = {"version": 1, "has_native_alerts": False, "agents": [{"pane_id": "%1", "title": "π", "state": "working"}]}


class StopWatch(Exception):
    pass


class Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Writer:
    def __init__(self, clock, duration=0.0):
        self.clock = clock
        self.duration = duration
        self.frames = []
        self.checks = 0

    def check_closed(self):
        self.checks += 1

    def __call__(self, frame):
        self.frames.append((self.clock(), frame))
        self.clock.now += self.duration


class SamplingTests(unittest.TestCase):
    def run_samples(self, snapshots, *, read_duration=0.0, write_duration=0.0):
        clock = Clock()
        writer = Writer(clock, write_duration)
        reads = []
        snapshots = iter(snapshots)
        tmux = Tmux(socket="/private/selected socket", start_server=False)

        def read(actual):
            self.assertIs(actual, tmux)
            try:
                snapshot = next(snapshots)
            except StopIteration:
                raise StopWatch from None
            reads.append(clock())
            clock.now += read_duration
            return snapshot

        with patch("workmux.activity_watch.agent_snapshot", side_effect=read), \
                patch("workmux.activity_watch.encode_snapshot", wraps=encode_snapshot) as encode, \
                patch("time.time", side_effect=AssertionError("wall clock used")):
            with self.assertRaises(StopWatch):
                watch_agent(tmux, writer, clock=clock, sleep=clock.sleep)
        return clock, writer, reads, encode.call_count

    def test_initial_output_is_immediate_and_uses_exact_m1_lf_bytes(self):
        clock, writer, reads, encodes = self.run_samples([ACTIVE])
        self.assertEqual(writer.frames, [(0.0, encode_snapshot(ACTIVE))])
        self.assertEqual(reads, [0.0])
        self.assertEqual(clock.sleeps, [1.0])
        self.assertEqual(encodes, 1)
        self.assertEqual(writer.frames[0][1].count(b"\n"), 1)
        self.assertIn("π".encode(), writer.frames[0][1])

    def test_unchanged_content_suppresses_output_and_encoding(self):
        _, writer, _, encodes = self.run_samples([EMPTY] * 10)
        self.assertEqual(writer.frames, [(0.0, encode_snapshot(EMPTY))])
        self.assertEqual(encodes, 1)
        self.assertEqual(writer.checks, 11)  # Also check before the terminating sample.

    def test_equality_is_decoded_content_not_dictionary_encoding_order(self):
        reordered = {"agents": [], "has_native_alerts": False, "version": 1}
        self.assertNotEqual(encode_snapshot(EMPTY), encode_snapshot(reordered))
        _, writer, _, encodes = self.run_samples([EMPTY, reordered, EMPTY])
        self.assertEqual(len(writer.frames), 1)
        self.assertEqual(encodes, 1)

    def test_full_unchanged_heartbeat_every_ten_monotonic_seconds(self):
        _, writer, _, encodes = self.run_samples([ACTIVE] * 21)
        self.assertEqual([at for at, _ in writer.frames], [0.0, 10.0, 20.0])
        self.assertEqual([frame for _, frame in writer.frames], [encode_snapshot(ACTIVE)] * 3)
        self.assertEqual(encodes, 3)

    def test_change_restarts_the_heartbeat_deadline(self):
        _, writer, _, _ = self.run_samples([EMPTY] * 8 + [ACTIVE] * 11)
        self.assertEqual([at for at, _ in writer.frames], [0.0, 8.0, 18.0])

    def test_removal_emits_empty_once_and_list_order_changes_are_visible(self):
        pair = {"version": 1, "has_native_alerts": False, "agents": [{"pane_id": "%1"}, {"pane_id": "%2"}]}
        reversed_pair = {"version": 1, "has_native_alerts": False, "agents": list(reversed(pair["agents"]))}
        _, writer, _, _ = self.run_samples([ACTIVE, EMPTY, EMPTY, pair, reversed_pair])
        self.assertEqual(writer.frames, [(0.0, encode_snapshot(ACTIVE)),
                                         (1.0, encode_snapshot(EMPTY)),
                                         (3.0, encode_snapshot(pair)),
                                         (4.0, encode_snapshot(reversed_pair))])

    def test_native_alert_only_changes_emit_without_fabricating_agent_rows(self):
        native = {"version": 1, "has_native_alerts": True, "agents": []}
        _, writer, _, _ = self.run_samples([EMPTY, native, native, EMPTY])
        self.assertEqual(writer.frames, [(0.0, encode_snapshot(EMPTY)),
                                         (1.0, encode_snapshot(native)),
                                         (3.0, encode_snapshot(EMPTY))])

    def test_read_and_write_time_are_included_in_sampling_cadence(self):
        clock, _, reads, _ = self.run_samples([ACTIVE] * 3, read_duration=0.25, write_duration=0.25)
        self.assertEqual(reads, [0.0, 1.0, 2.0])
        self.assertEqual(clock.sleeps, [0.5, 0.75, 0.75])

    def test_heartbeat_deadline_starts_after_the_last_successful_write(self):
        _, writer, _, encodes = self.run_samples([ACTIVE] * 23, read_duration=0.25, write_duration=0.25)
        self.assertEqual([at for at, _ in writer.frames], [0.25, 11.25, 22.25])
        self.assertEqual(encodes, 3)

    def test_slow_samples_skip_slots_without_a_catchup_burst(self):
        clock, _, reads, _ = self.run_samples([ACTIVE] * 3, read_duration=2.5)
        self.assertEqual(reads, [0.0, 3.0, 6.0])
        self.assertEqual(clock.sleeps, [0.5] * 3)

    def test_query_timeout_is_fatal_with_no_fabricated_empty_or_replayed_frame(self):
        for prefix in ([], [ACTIVE, ACTIVE]):
            clock = Clock()
            writer = Writer(clock)
            with self.subTest(prefix=prefix), \
                    patch("workmux.activity_watch.agent_snapshot",
                          side_effect=[*prefix, WorkmuxError("tmux read timed out.")]):
                with self.assertRaisesRegex(WorkmuxError, "tmux read timed out"):
                    watch_agent(Tmux(), writer, clock=clock, sleep=clock.sleep)
            self.assertEqual([frame for _, frame in writer.frames],
                             [encode_snapshot(ACTIVE)] if prefix else [])

    def test_encoding_error_writes_nothing_for_failed_sample(self):
        clock = Clock()
        writer = Writer(clock)
        with patch("workmux.activity_watch.agent_snapshot", return_value={"title": "\udcff"}):
            with self.assertRaisesRegex(WorkmuxError, "UTF-8 JSON"):
                watch_agent(Tmux(), writer, clock=clock, sleep=clock.sleep)
        self.assertEqual(writer.frames, [])

    def test_closed_reader_is_checked_before_a_suppressed_sample(self):
        clock = Clock()
        writer = Writer(clock)
        with patch("workmux.activity_watch.agent_snapshot", return_value=ACTIVE) as read, \
                patch.object(writer, "check_closed", side_effect=[None, BrokenPipeError]):
            with self.assertRaises(BrokenPipeError):
                watch_agent(Tmux(), writer, clock=clock, sleep=clock.sleep)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(len(writer.frames), 1)
        self.assertEqual(clock(), 1.0)

    def test_output_failure_stops_sampling_without_retry(self):
        clock = Clock()
        writer = Writer(clock)
        with patch("workmux.activity_watch.agent_snapshot", return_value=ACTIVE) as read, \
                patch.object(Writer, "__call__", side_effect=WorkmuxError("output timed out")) as write:
            with self.assertRaisesRegex(WorkmuxError, "output timed out"):
                watch_agent(Tmux(), writer, clock=clock, sleep=clock.sleep)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(write.call_count, 1)
        self.assertEqual(clock.sleeps, [])


class ActivityWriterTests(unittest.TestCase):
    def setUp(self):
        self.reader, self.output = os.pipe()
        self.addCleanup(os.close, self.output)
        self.addCleanup(self.close_reader)

    def close_reader(self):
        if self.reader is not None:
            os.close(self.reader)
            self.reader = None

    def test_direct_output_and_original_blocking_mode_restored(self):
        for original in (True, False):
            os.set_blocking(self.output, original)
            with ActivityWriter(self.output) as writer:
                self.assertFalse(os.get_blocking(self.output))
                writer.check_closed()
                writer(encode_snapshot(EMPTY))
                self.assertEqual(os.read(self.reader, 4096), encode_snapshot(EMPTY))
            self.assertEqual(os.get_blocking(self.output), original)

    def test_regular_file_output_also_works(self):
        with tempfile.TemporaryFile() as output:
            with ActivityWriter(output.fileno()) as writer:
                writer.check_closed()
                writer(encode_snapshot(EMPTY))
            output.seek(0)
            self.assertEqual(output.read(), encode_snapshot(EMPTY))

    def test_partial_writes_advance_without_replaying_bytes(self):
        seen = []
        sizes = iter([2, 1, 3])

        def write(fd, remaining):
            self.assertEqual(fd, self.output)
            seen.append(bytes(remaining))
            return next(sizes)

        with ActivityWriter(self.output) as writer, patch("os.write", side_effect=write):
            writer(b"abcdef")
        self.assertEqual(seen, [b"abcdef", b"cdef", b"def"])

    def test_no_reader_detected_without_writing_or_waiting_for_heartbeat(self):
        with ActivityWriter(self.output) as writer:
            self.close_reader()
            with patch("os.write") as write, self.assertRaises(BrokenPipeError):
                writer.check_closed()
            write.assert_not_called()
        self.assertTrue(os.get_blocking(self.output))

    def test_blocked_output_times_out_at_one_total_frame_deadline(self):
        clock = Clock()

        class Poll:
            waits = []

            def poll(self, milliseconds):
                self.waits.append(milliseconds)
                clock.now += milliseconds / 1000
                return []

        with ActivityWriter(self.output, clock=clock) as writer:
            poll = Poll()
            writer._poll = poll
            with patch("os.write", side_effect=BlockingIOError), \
                    self.assertRaisesRegex(WorkmuxError, "output timed out"):
                writer(b"one bounded frame")
        self.assertEqual(clock(), 3.0)
        self.assertEqual(poll.waits, [3000])
        self.assertTrue(os.get_blocking(self.output))

    def test_partial_progress_does_not_reset_output_deadline(self):
        clock = Clock()

        def write(fd, remaining):
            clock.now += 1.0
            return 1

        with ActivityWriter(self.output, clock=clock) as writer, \
                patch("os.write", side_effect=write) as write, \
                self.assertRaisesRegex(WorkmuxError, "output timed out"):
            writer(b"four")
        self.assertEqual(write.call_count, 3)
        self.assertEqual(clock(), 3.0)

    def test_pipe_closing_during_blocked_write_propagates_quiet_exit_signal(self):
        with ActivityWriter(self.output) as writer:
            class Poll:
                def poll(self, milliseconds):
                    return [(writer.fd, select.POLLERR)]
            writer._poll = Poll()
            with patch("os.write", side_effect=BlockingIOError), self.assertRaises(BrokenPipeError):
                writer(b"frame")

    def test_other_output_errors_have_payload_free_diagnostics(self):
        with ActivityWriter(self.output) as writer, \
                patch("os.write", side_effect=OSError(errno.EIO, "secret path or payload")), \
                self.assertRaises(WorkmuxError) as error:
            writer(b"private activity")
        self.assertEqual(str(error.exception), "Cannot write agent activity output.")

    def test_interrupt_restores_descriptor_state(self):
        with self.assertRaises(KeyboardInterrupt):
            with ActivityWriter(self.output):
                raise KeyboardInterrupt
        self.assertTrue(os.get_blocking(self.output))
