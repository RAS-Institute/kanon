"""Run calls at the same time, or one held up by another, each with its own database connection,
for tests of what concurrent requests do. Such a test needs `committed_db` (`tests/conftest.py`):
one thread's writes are invisible to another until they commit."""

import contextvars
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Final

import pytest
from django.db import connection, transaction

WAIT_SECONDS: Final = 30


def run_concurrently(
    *calls: Callable[[], object], caught: tuple[type[Exception], ...]
) -> list[object]:
    """What each call returned, or raised if it is one of `caught`, in the order given.

    Each call runs in a copy of the caller's context: a new thread starts with an empty one,
    which would lose the audit origin the test declared (`kanon.audit.origins`).
    """
    outcomes: list[object] = [None] * len(calls)
    contexts = [contextvars.copy_context() for _ in calls]

    def run(index: int) -> None:
        try:
            outcomes[index] = contexts[index].run(calls[index])
        except caught as error:
            outcomes[index] = error
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(index,)) for index in range(len(calls))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes


def run_held_up[T](first: Callable[[], object], second: Callable[[], T]) -> T:
    """What `second` returns, or raises, when it starts before `first` has committed and has to
    wait for a lock that `first` holds. `first` commits only once PostgreSQL reports the wait, so
    the interleaving is the same every time; a `second` that ends without waiting fails the test.
    """

    def run_second() -> T:
        try:
            return second()
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            first()
            running = pool.submit(contextvars.copy_context().run, run_second)
            _wait_until_held_up(running.done)
        return running.result()


def _wait_until_held_up(has_ended: Callable[[], bool]) -> None:
    """Return once another connection waits for a lock this one holds."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline and not has_ended():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks "
                "WHERE NOT granted AND pg_backend_pid() = ANY(pg_blocking_pids(pid))"
            )
            if cursor.fetchone() != (0,):
                return
        time.sleep(0.01)
    pytest.fail("the second call did not wait for a lock the first one holds")
