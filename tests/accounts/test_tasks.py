"""The worker's jobs that delete expired sessions and old ended jobs."""

from datetime import timedelta

import pytest
from django.contrib.sessions.models import Session
from django.db import connection
from django.test import Client
from django.utils import timezone
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob

from tests.factories import make_user
from tests.worker import run_queued_jobs

# Any task will do: these jobs are never run, only given a state and an age.
OLD_TASK = "accounts.forget_expired_attempts"


def make_job(status: str, days_ago: int) -> int:
    """A job that reached the state that many days ago."""
    job_id = app.configure_task(OLD_TASK).defer(timestamp=0)
    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE procrastinate_jobs SET status = %s::procrastinate_job_status WHERE id = %s",
            [status, job_id],
        )
        cursor.execute(
            "UPDATE procrastinate_events SET at = now() - make_interval(days => %s)"
            " WHERE job_id = %s",
            [days_ago, job_id],
        )
    return job_id


@pytest.mark.usefixtures("committed_db")
def test_the_worker_deletes_expired_sessions_and_leaves_the_others() -> None:
    ended, open_one = Client(), Client()
    ended.force_login(make_user())
    open_one.force_login(make_user())
    Session.objects.filter(session_key=ended.session.session_key).update(
        expire_date=timezone.now() - timedelta(seconds=1)
    )
    app.configure_task("accounts.delete_expired_sessions").defer(timestamp=0)

    run_queued_jobs()

    kept = [session.session_key for session in Session.objects.all()]
    assert kept == [open_one.session.session_key]


@pytest.mark.usefixtures("committed_db")
def test_the_worker_deletes_old_ended_jobs_and_keeps_failed_ones_for_ninety_days() -> None:
    old = {make_job("succeeded", 8), make_job("failed", 91), make_job("cancelled", 91)}
    kept = {
        make_job("succeeded", 6),
        make_job("failed", 89),
        # Not ended, however old: the sweep takes it up again.
        make_job("doing", 400),
    }
    app.configure_task("accounts.delete_ended_jobs").defer(timestamp=0)

    run_queued_jobs()

    left = set(ProcrastinateJob.objects.values_list("pk", flat=True))
    assert left & (old | kept) == kept
