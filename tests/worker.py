"""Run the worker inline: every queued job, in this process, until none is left.

The worker reads jobs over a connection of its own, as in production, so a test that uses this
needs the `committed_db` fixture (`tests/conftest.py`): a job deferred in an uncommitted test
transaction is invisible to it. Tasks run in the worker's threads, so they see what the test
patches in this process.
"""

from django.db import connection
from django.db.backends.utils import CursorWrapper
from procrastinate.contrib.django import app
from procrastinate.contrib.django.django_connector import DjangoConnector
from procrastinate.contrib.django.models import ProcrastinateJob


def run_queued_jobs() -> None:
    # Django's connector serves the web process; a worker needs one of its own, as
    # `manage.py procrastinate worker` builds it.
    connector = app.connector
    assert isinstance(connector, DjangoConnector)
    with app.replace_connector(connector.get_worker_connector()):
        app.run_worker(wait=False, install_signal_handlers=False, listen_notify=False)


def queued_jobs(task_name: str) -> list[ProcrastinateJob]:
    """The jobs of the task, oldest first, in whatever state they are."""
    return list(ProcrastinateJob.objects.filter(task_name=task_name).order_by("id"))


def start_on_live_worker(job: ProcrastinateJob) -> None:
    """Mark the job running on a worker whose heartbeat is current, as a worker does."""
    with connection.cursor() as cursor:
        cursor.execute("INSERT INTO procrastinate_workers DEFAULT VALUES RETURNING id")
        (worker_id,) = cursor.fetchone()
        _start(cursor, job, worker_id)


def start_on_dead_worker(job: ProcrastinateJob) -> None:
    """Mark the job running on a worker that has since died: Procrastinate prunes a worker with
    no heartbeat, which leaves its running jobs `doing` with no worker."""
    with connection.cursor() as cursor:
        _start(cursor, job, None)


def _start(cursor: CursorWrapper, job: ProcrastinateJob, worker_id: int | None) -> None:
    cursor.execute(
        "UPDATE procrastinate_jobs SET status = 'doing', worker_id = %s WHERE id = %s",
        [worker_id, job.id],
    )
