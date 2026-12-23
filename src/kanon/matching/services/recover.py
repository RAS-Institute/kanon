"""Jobs whose worker died: taken up again, and given up after a bounded number of attempts.

A worker that is killed (a restart, the machine's OOM killer) leaves its job `doing`, and
Procrastinate does not run that job again by itself. Its worker is judged by its heartbeat
(`kanon.documents.selectors.live_workers`), so a slow job on a live worker is left alone. The
periodic sweep calls this. Its own job needs no recovery: the next one does the same work.
Evaluation's sweep recovers its jobs with the same function (`recover_jobs`).
"""

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Final

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from procrastinate.contrib.django.django_connector import DjangoConnector
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.manager import JobManager

from kanon.documents.selectors import live_workers
from kanon.matching.services.assess import ASSESS_TASK, record_run_failure
from kanon.matching.services.embed import EMBED_DOCUMENT_TASK, give_up_embedding
from kanon.matching.services.rationale import EXPLAIN_TASK, record_rationale_failure

# How often a job may start in all, retries after an error included, before one whose worker
# died is given up: the job itself may be what kills its worker.
MAX_ATTEMPTS: Final = 3

# What to mark failed when a job of a task is given up, by task name, from the job's arguments and
# the reason. Each leaves alone what no longer exists or has finished meanwhile, so one job never
# stops the rest.
type GiveUp = Mapping[str, Callable[[dict[str, int], str], None]]

_GIVE_UP: Final[GiveUp] = MappingProxyType(
    {
        EMBED_DOCUMENT_TASK: lambda args, reason: give_up_embedding(
            args["document_id"], args["organisation_id"], args["space_id"], reason
        ),
        ASSESS_TASK: lambda args, reason: record_run_failure(
            args["run_id"], args["organisation_id"], reason
        ),
        EXPLAIN_TASK: lambda args, reason: record_rationale_failure(
            args["proposal_id"], args["organisation_id"], reason
        ),
    }
)


def recover_dead_jobs() -> None:
    """`recover_jobs` for matching: a job given up marks its document's embedding, its run or its
    rationale failed."""
    recover_jobs(_GIVE_UP)


def recover_jobs(give_up: GiveUp) -> None:
    """Queue each job of the tasks in `give_up` whose worker died again, or, at its last
    attempt, close it and mark its work failed as `give_up` says.

    The jobs stay locked until the commit, and one locked by another sweep is skipped, so two
    sweeps never queue one job twice."""
    # In the worker, `app` has a connection of its own, which would wait for ever for the rows
    # locked here. This manager works on Django's, inside the transaction.
    jobs = JobManager(DjangoConnector())
    with transaction.atomic():
        dead = (
            ProcrastinateJob.objects.filter(status="doing", task_name__in=give_up)
            .exclude(worker__in=live_workers())
            .select_for_update(skip_locked=True)
            .order_by("id")
        )
        for job in dead:
            if job.attempts + 1 >= MAX_ATTEMPTS:
                give_up[job.task_name](job.args, _given_up_reason())
                # Procrastinate closes a running job marked for abortion as failed, instead of
                # queueing it, when it is retried below.
                jobs.cancel_job_by_id(job.pk, abort=True)
            jobs.retry_job_by_id(job.pk, retry_at=timezone.now())


def _given_up_reason() -> str:
    return _(
        "The process doing this work ended before it had finished, and after several attempts "
        "Kanon stopped trying. Start it again; if this happens again, ask your administrator, "
        "who can find the details in the worker's log."
    )
