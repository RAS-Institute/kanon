"""Fixtures shared by every test package. Test data comes from `tests/factories.py`."""

import contextvars
import functools
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from django.core.handlers.wsgi import WSGIHandler
from django.core.management.base import BaseCommand
from django.db import connection
from django.test.client import ClientHandler
from procrastinate.tasks import Task
from pytest_django import DjangoDbBlocker, Settings
from pytest_django.fixtures import validate_django_db

from kanon.ai.testing import use_fake_models
from kanon.audit.origins import Origin, declared_origin
from tests.factories import without_rerank
from tests.migrations import migrate_to_latest

# pytester runs a pytest session inside a test: tests/test_conftest.py uses it to show the hook
# below refusing a bare transactional marker.
pytest_plugins = ["pytester"]

TRUNCATE_TRIGGER = "audit_auditevent_refuse_truncate"
PROCRASTINATE_TABLES = (
    "procrastinate_jobs, procrastinate_events, procrastinate_periodic_defers, procrastinate_workers"
)
BARE_TRANSACTION_REFUSAL = (
    "django_db(transaction=True) cannot empty the database after the test: the audit log's "
    "append-only trigger refuses the TRUNCATE. Request the `committed_db` fixture instead "
    '(tests/conftest.py), for example with @pytest.mark.usefixtures("committed_db").'
)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Refuse a test marked `django_db(transaction=True)` before it runs, naming `committed_db`.
    Without this, such a test fails only at teardown, with a flush error that names neither
    the trigger nor the fixture that works around it."""
    marker = item.get_closest_marker("django_db")
    if marker is not None:
        transaction, *_ = validate_django_db(marker)
        if transaction:
            pytest.fail(BARE_TRANSACTION_REFUSAL, pytrace=False)


@pytest.fixture
def committed_db(
    _audit_truncate_trigger_restored: None,
    transactional_db: None,  # noqa: ARG001 -- requested for its setup, as pytest-django requires
) -> Iterator[None]:
    """A database whose writes commit, for tests that need a second connection to see them
    (threads) or that must run outside the test transaction.

    pytest-django empties the database after such a test with one TRUNCATE of every table,
    which the audit log's append-only trigger refuses. So the trigger is disabled just before
    that flush and enabled again just after it: pytest tears fixtures down in the reverse order
    of the parameters here, so this fixture's teardown runs first, then the flush, then the
    restore. Use this fixture instead of `django_db(transaction=True)`, whose marker would set up
    the flush before this fixture and so run it after the restore.

    The job queue is emptied here as well. Procrastinate's tables are not managed by Django, so
    the flush leaves them as they are, and the worker of a later test (`tests/worker.py`) would
    run this test's jobs.
    """
    yield
    with connection.cursor() as cursor:
        cursor.execute(f"TRUNCATE {PROCRASTINATE_TABLES} CASCADE")
        cursor.execute(f"ALTER TABLE audit_auditevent DISABLE TRIGGER {TRUNCATE_TRIGGER}")


@pytest.fixture
def latest_migrations_after(committed_db: None) -> Iterator[None]:  # noqa: ARG001 -- requested for its setup
    """`committed_db` for a test that undoes migrations (`tests/migrations.py`): every app is at
    its latest migration again before the flush, whether or not the test ran to its end."""
    yield
    migrate_to_latest()


@pytest.fixture
def _audit_truncate_trigger_restored(django_db_blocker: DjangoDbBlocker) -> Iterator[None]:
    yield
    with django_db_blocker.unblock(), connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE audit_auditevent ENABLE TRIGGER {TRUNCATE_TRIGGER}")


@pytest.fixture
def fake_models(request: pytest.FixtureRequest) -> Iterator[None]:
    """The test's models are the fakes: an embedder, a reranker and a chat model that echoes.

    The database is the test's transaction, or, for a test that asks for `committed_db` too, the
    committed one. That one is requested first here, so that the flush after the test finds the
    audit log's trigger disabled whichever order the test names the two in.
    """
    request.getfixturevalue("committed_db" if "committed_db" in request.fixturenames else "db")
    with use_fake_models():
        yield


@pytest.fixture
def fake_models_without_rerank(fake_models: None) -> None:  # noqa: ARG001 -- requested for its setup
    """`fake_models` with no reranker active, so that passages rank by similarity alone."""
    without_rerank()


@pytest.fixture(autouse=True)
def media_root(settings: Settings, tmp_path: Path) -> Path:
    """Every test stores files under its own temporary directory, never the configured media
    root. Apart from `tmp_path` itself, where a test may write files of its own."""
    root = tmp_path / "media"
    settings.MEDIA_ROOT = root
    return root


@pytest.fixture(autouse=True)
def _audit_origin_of_direct_calls(request: pytest.FixtureRequest) -> Iterator[None]:
    """Run each test's own code with the audit origin `cli` declared, unless the test is marked
    `undeclared_origin`.

    `audit.record` refuses an event with no origin, and each entry point declares one
    (`kanon.audit.origins`). A test that calls a service or a factory directly is not an entry
    point: it stands where the operator at a shell on the server stands, which is `cli`. The
    entry points a test drives do not inherit this declaration (`_entry_points_start_undeclared`
    below), so one that forgets its own fails its first test that records an event. A test of
    `record` itself with nothing declared is marked `undeclared_origin`.
    """
    if request.node.get_closest_marker("undeclared_origin") is not None:
        yield
        return
    with declared_origin(Origin.CLI):
        yield


# The ways a test drives an entry point: the request handler of the test client or of the WSGI
# application itself (every view, the admin and the API), a management command run by
# `call_command`, and a Procrastinate task, whether called directly or by the inline worker
# (`tests/worker.py`), which calls it the same way.
ENTRY_POINTS: tuple[tuple[type, str], ...] = (
    (ClientHandler, "__call__"),
    (WSGIHandler, "__call__"),
    (BaseCommand, "execute"),
    (Task, "__call__"),
)


@pytest.fixture(autouse=True)
def _entry_points_start_undeclared(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run every entry point a test drives in a fresh `contextvars.Context`, as production
    runs each request, command and job: with no audit origin declared until the entry point
    declares its own.

    Without this, the entry point would inherit the `cli` the test runs under, and one that
    forgets `declared_origin` would record its events as `cli` and pass every test, then raise
    `UndeclaredOriginError` at its first event in production. It would also run
    a service called with no actor as the operator, who may do anything.
    """
    for owner, name in ENTRY_POINTS:
        monkeypatch.setattr(owner, name, _in_fresh_context(getattr(owner, name)))


def _in_fresh_context[**P, R](run: Callable[P, R]) -> Callable[P, R]:
    @functools.wraps(run)
    def fresh(*args: P.args, **kwargs: P.kwargs) -> R:
        return contextvars.Context().run(run, *args, **kwargs)

    return fresh
