"""Bounded stdout transport and monotonic sampling for public activity frames."""

import errno
import math
import os
import select
import time
from typing import Callable, Protocol

from .activity import agent_snapshot, encode_snapshot
from .core import Tmux, WorkmuxError


_SAMPLE_INTERVAL = 1.0
_HEARTBEAT_INTERVAL = 10.0
_WRITE_TIMEOUT = 3.0


class FrameWriter(Protocol):
    def __call__(self, frame: bytes) -> None: ...

    def check_closed(self) -> None: ...


class ActivityWriter:
    """Write one frame directly, without an unbounded buffer or blocking pipe.

    The context restores the descriptor's original blocking mode. No Python
    stdout buffer is involved, so a closed pipe cannot trigger a flush retry at
    interpreter shutdown. Polling also detects a closed reader during otherwise
    quiet samples, without manufacturing extra heartbeat frames.
    """

    def __init__(self, fd: int, *, clock: Callable[[], float] = time.monotonic):
        self.fd = fd
        self.clock = clock
        self._blocking: bool | None = None
        self._poll = select.poll()

    def __enter__(self) -> "ActivityWriter":
        try:
            self._blocking = os.get_blocking(self.fd)
            self._poll.register(self.fd, select.POLLOUT)
            os.set_blocking(self.fd, False)
        except OSError as error:
            raise WorkmuxError("Cannot open agent activity output.") from error
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if self._blocking is not None:
            try:
                os.set_blocking(self.fd, self._blocking)
            except OSError:
                if exc_type is None:
                    raise WorkmuxError("Cannot restore agent activity output.") from None

    def _check_events(self, events: list[tuple[int, int]]) -> None:
        for _, flags in events:
            if flags & select.POLLNVAL:
                raise WorkmuxError("Agent activity output is no longer open.")
            if flags & (select.POLLERR | select.POLLHUP):
                raise BrokenPipeError(errno.EPIPE, "Agent activity reader closed.")

    def check_closed(self) -> None:
        self._check_events(self._poll.poll(0))

    def __call__(self, frame: bytes) -> None:
        deadline = self.clock() + _WRITE_TIMEOUT
        remaining_frame = memoryview(frame)
        try:
            while remaining_frame:
                remaining = deadline - self.clock()
                if remaining <= 0:
                    raise WorkmuxError("Agent activity output timed out.")
                try:
                    written = os.write(self.fd, remaining_frame)
                except BlockingIOError:
                    events = self._poll.poll(math.ceil(remaining * 1000))
                    self._check_events(events)
                    continue
                if written <= 0:
                    raise WorkmuxError("Cannot write agent activity output.")
                remaining_frame = remaining_frame[written:]
        except BrokenPipeError:
            raise
        except OSError as error:
            raise WorkmuxError("Cannot write agent activity output.") from error


def watch_agent(tmux: Tmux, writer: FrameWriter, *,
                clock: Callable[[], float] = time.monotonic,
                sleep: Callable[[float], None] = time.sleep) -> None:
    """Emit initial/changed snapshots and a full ten-second heartbeat.

    Only the last emitted decoded snapshot is retained. A sample or output
    failure ends the stream; neither a stale frame nor an empty replacement is
    sent. Missed sampling slots are skipped rather than queued or replayed.
    """
    previous = None
    last_emitted = None
    next_sample = clock()
    while True:
        writer.check_closed()
        snapshot = agent_snapshot(tmux)
        now = clock()
        if (previous is None or snapshot != previous or
                last_emitted is not None and now - last_emitted >= _HEARTBEAT_INTERVAL):
            writer(encode_snapshot(snapshot))
            previous = snapshot
            last_emitted = clock()
        now = clock()
        next_sample += max(1, math.floor((now - next_sample) / _SAMPLE_INTERVAL) + 1) * _SAMPLE_INTERVAL
        sleep(max(0.0, next_sample - now))
