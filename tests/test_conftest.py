"""The shared test configuration in `tests/conftest.py`, run in a pytest session of its own."""

from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.test import Client
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.tasks import Task

from kanon.accounts.models import Organisation
from kanon.audit import services as audit
from kanon.audit.errors import UndeclaredOriginError
from kanon.audit.middleware import AuditOriginMiddleware
from tests.factories import make_organisation, make_superuser

CONFTEST = Path(__file__).with_name("conftest.py")


def test_bare_transactional_marker_fails_and_names_committed_db(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The copied conftest.py imports `tests.factories`, which the other directory does not hold.
    monkeypatch.setenv("PYTHONPATH", str(CONFTEST.parent.parent))
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makepyfile(
        """
        import pytest

        @pytest.mark.django_db(transaction=True)
        def test_marked_transactional():
            pass

        @pytest.mark.django_db(True)
        def test_marked_transactional_by_position():
            pass
        """
    )

    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")

    result.assert_outcomes(errors=2)
    result.stdout.fnmatch_lines(["*Request the `committed_db` fixture instead*"])


@pytest.mark.usefixtures("committed_db")
@pytest.mark.parametrize("turn", ["first", "second"])
def test_a_job_queued_by_a_committed_test_is_gone_for_the_next(turn: str) -> None:
    """Whichever of the two runs second finds the other's job unless the fixture empties the
    queue: the worker of a later test would run it."""
    assert not ProcrastinateJob.objects.exists()

    app.configure_task(f"tests.{turn}", allow_unknown=True).defer()


# The entry points a test drives start with no audit origin declared, though the test's own code
# runs under `cli` (`_entry_points_start_undeclared` in tests/conftest.py): each test below adds
# an entry point that forgets to declare one, and shows that its first event is refused.


@pytest.mark.django_db
def test_a_task_that_declares_no_origin_cannot_record_an_event() -> None:
    organisation = make_organisation()

    def forgetful(organisation_id: int) -> None:
        stored = Organisation.objects.get(pk=organisation_id)
        audit.record(None, "test.recorded", stored, {}, stored)

    task: Task[[int], None, [int]] = Task(
        forgetful, blueprint=app, name="tests.forgetful", queue="default"
    )

    with pytest.raises(UndeclaredOriginError):
        task(organisation.pk)


class ForgetfulCommand(BaseCommand):
    def handle(self, *_args: object, **_options: object) -> None:
        organisation = Organisation.objects.get()
        audit.record(None, "test.recorded", organisation, {}, organisation)


@pytest.mark.django_db
def test_a_command_that_declares_no_origin_cannot_record_an_event() -> None:
    make_organisation()

    with pytest.raises(UndeclaredOriginError):
        call_command(ForgetfulCommand())


@pytest.mark.django_db
def test_a_request_whose_middleware_declares_no_origin_cannot_record_an_event(
    client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        AuditOriginMiddleware,
        "__call__",
        lambda middleware, request: middleware.get_response(request),
    )
    client.force_login(make_superuser())

    with pytest.raises(UndeclaredOriginError):
        client.post(
            "/admin/accounts/user/add/",
            {"email": "new.person@example.org", "name": "", "usable_password": "false"},
        )
