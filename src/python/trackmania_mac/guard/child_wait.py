"""Wait for a child's exit or a stop signal without polling.

A session's host processes each wait for hours on one child. ChildWait.wait()
only decides when their loop runs again: the loop still reads its own flags,
reaps the child and decides the outcome, so a wake-up too many is harmless.
"""

import os
import select
import signal
import time

# The longest one wait() lasts: a bound on the delay should an event ever be missed.
MAX_WAIT = 0.25
# The sleep used instead when the kernel queue is not available.
FALLBACK_POLL = 0.05
# The child's exit was announced, but it may not be reapable for a moment yet.
EXIT_POLL = 0.001


class ChildWait:
    """Wakes on the child's exit, SIGINT, SIGTERM, SIGHUP and changes in DIRECTORY.

    Create it before the loop first checks its flags, after installing the
    signal handlers and while the child is unreaped: what happens between a
    check and the wait then stays queued. Python restarts an interrupted
    kqueue wait, so a handler alone would not end it; the signal events do.
    Neither descriptor is inherited by child processes. Creating it never
    raises OSError, because the child is already running by then.
    """

    def __init__(self, pid, directory=None):
        self._queue = None
        self._directory = None
        self._exited = False
        try:
            self._queue = select.kqueue()
            changes = [
                select.kevent(signum, select.KQ_FILTER_SIGNAL, select.KQ_EV_ADD)
                for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
            ]
            if directory is not None:
                self._directory = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                changes.append(
                    select.kevent(
                        self._directory,
                        select.KQ_FILTER_VNODE,
                        select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                        select.KQ_NOTE_WRITE,
                    )
                )
            self._queue.control(changes, 0, 0)
            exit_event = select.kevent(
                pid,
                select.KQ_FILTER_PROC,
                select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                select.KQ_NOTE_EXIT,
            )
            try:
                self._queue.control([exit_event], 0, 0)
            except ProcessLookupError:
                self._exited = True
        except OSError:
            self.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    def close(self):
        if self._queue is not None:
            self._queue.close()
            self._queue = None
        if self._directory is not None:
            os.close(self._directory)
            self._directory = None

    def wait(self, limit=float("inf")):
        """Return after the next event, or after MAX_WAIT or LIMIT seconds without one."""
        limit = max(0, limit)
        if self._queue is None:
            time.sleep(min(FALLBACK_POLL, limit))
            return
        if self._exited:
            time.sleep(min(EXIT_POLL, limit))
            return
        try:
            events = self._queue.control(None, 8, min(MAX_WAIT, limit))
        except OSError:
            self.close()
            return
        self._exited = any(event.filter == select.KQ_FILTER_PROC for event in events)
