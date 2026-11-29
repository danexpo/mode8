"""Per-test time limits for tests that talk to a mock server or a subprocess (no pytest in this suite).

A test that waits on a server which never answers must fail, not hang the whole ``unittest discover`` run.
Use the mixin on the TestCase class (every test gets the class limit) or the decorator on one test::

    class GenTests(TimeLimitMixin, unittest.TestCase):
        time_limit = 60            # seconds per test (default 120)

    @time_limit(30)
    def test_something(self): ...

POSIX only (``SIGALRM`` in the main thread, which is where unittest runs tests); elsewhere both are no-ops.
"""
from __future__ import annotations

import functools
import signal
import threading

DEFAULT_LIMIT = 120


class TestTimeout(AssertionError):
    """Raised inside a test that ran past its time limit (an AssertionError, so it reports as FAIL)."""


def _can_alarm() -> bool:
    return hasattr(signal, "SIGALRM") and threading.current_thread() is threading.main_thread()


def _arm(seconds: float, what: str):
    if not _can_alarm() or not seconds:
        return None

    def on_alarm(signum, frame):  # noqa: ARG001
        raise TestTimeout(f"{what} ran longer than {seconds:g} s (a mock server or subprocess never answered?)")

    previous = signal.signal(signal.SIGALRM, on_alarm)
    signal.setitimer(signal.ITIMER_REAL, float(seconds))
    return previous


def _disarm(previous) -> None:
    if previous is None:
        return
    signal.setitimer(signal.ITIMER_REAL, 0)
    signal.signal(signal.SIGALRM, previous)


def time_limit(seconds: float):
    """Decorator: fail the test with :class:`TestTimeout` after `seconds`."""

    def wrap(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            previous = _arm(seconds, fn.__qualname__)
            try:
                return fn(*args, **kwargs)
            finally:
                _disarm(previous)

        return inner

    return wrap


class TimeLimitMixin:
    """TestCase mixin: every test (setUp + test + tearDown) fails after ``time_limit`` seconds."""

    time_limit: float = DEFAULT_LIMIT

    def run(self, result=None):  # type: ignore[override]
        previous = _arm(self.time_limit, self.id())
        try:
            return super().run(result)  # type: ignore[misc]
        finally:
            _disarm(previous)
