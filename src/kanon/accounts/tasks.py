"""The worker's jobs that delete what is no longer needed: the names and addresses of failed
logins (`kanon.accounts.login_throttle`), sessions past their end, and old finished jobs."""

from typing import Final

from django.contrib.sessions.backends.db import SessionStore
from procrastinate import JobContext
from procrastinate.contrib.django import app

from kanon.accounts.login_throttle import forget_expired_attempts
from kanon.audit.origins import Origin, declared_origin

# A succeeded job says nothing its result does not. One that ended otherwise is what an operator
# looks for, in the admin, when somebody reports a problem.
KEEP_SUCCEEDED_JOBS_HOURS: Final = 7 * 24
KEEP_OTHER_ENDED_JOBS_HOURS: Final = 90 * 24


@app.periodic(cron="*/5 * * * *")
@app.task(name="accounts.forget_expired_attempts")
def forget_expired_attempts_job(timestamp: int) -> None:  # noqa: ARG001 -- Procrastinate passes each periodic job the time it was due
    with declared_origin(Origin.WORKER):
        forget_expired_attempts()


# Hourly, not nightly: a run missed while the machine is off is not made up for.
@app.periodic(cron="20 * * * *")
@app.task(name="accounts.delete_expired_sessions")
def delete_expired_sessions_job(timestamp: int) -> None:  # noqa: ARG001 -- Procrastinate passes each periodic job the time it was due
    with declared_origin(Origin.WORKER):
        SessionStore.clear_expired()


# Kanon reads the rows of waiting and running jobs only, so an ended one can go.
@app.periodic(cron="40 * * * *")
@app.task(name="accounts.delete_ended_jobs", pass_context=True)
async def delete_ended_jobs_job(context: JobContext, timestamp: int) -> None:  # noqa: ARG001 -- Procrastinate passes each periodic job the time it was due
    jobs = context.app.job_manager
    with declared_origin(Origin.WORKER):
        await jobs.delete_old_jobs(KEEP_SUCCEEDED_JOBS_HOURS)
        await jobs.delete_old_jobs(
            KEEP_OTHER_ENDED_JOBS_HOURS,
            include_failed=True,
            include_cancelled=True,
            include_aborted=True,
        )
