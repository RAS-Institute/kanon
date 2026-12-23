"""Matching jobs whose worker died are taken up again by the sweep, and given up after a bounded
number of attempts with a reason a person can read."""

import pytest
from django.db import connection
from django.test import Client
from django.urls import reverse
from procrastinate.contrib.django import app

from kanon.accounts.permissions import Role
from kanon.matching.models import AssessmentRun, Proposal, RationaleState, RunState
from kanon.matching.selectors import fully_embedded, latest_rationale
from kanon.matching.services import rationale
from kanon.matching.services.assess import ASSESS_TASK, assess, queue_assessment
from kanon.matching.services.embed import EMBED_DOCUMENT_TASK, defer_document_embedding
from kanon.matching.services.rationale import EXPLAIN_TASK
from kanon.matching.services.recover import MAX_ATTEMPTS, recover_dead_jobs
from tests.factories import logged_in_member, make_ready_document, make_run
from tests.matching.test_assess import (
    INVENTORY,
    member_organisation,
    proposals_of,
    published_version,
)
from tests.matching.test_embedding import organisation_with_document, space
from tests.matching.test_review import proposal_of, ranked_run
from tests.worker import (
    queued_jobs,
    run_queued_jobs,
    start_on_dead_worker,
    start_on_live_worker,
)

GIVEN_UP = "after several attempts Kanon stopped trying"
START = reverse("matching:start")

pytestmark = pytest.mark.usefixtures("committed_db", "fake_models_without_rerank")


def sweep_and_work() -> None:
    """One periodic sweep, then every job it leaves waiting, on a live worker."""
    app.configure_task("matching.sweep_embeddings", allow_unknown=False).defer(timestamp=0)
    run_queued_jobs()


def die_at_every_attempt(task_name: str) -> None:
    """The task's one job kills each worker that takes it, until the sweep gives it up."""
    for _attempt in range(MAX_ATTEMPTS):
        (job,) = queued_jobs(task_name)
        assert job.status == "todo"
        start_on_dead_worker(job)
        recover_dead_jobs()


def queued_run() -> AssessmentRun:
    version = published_version()
    organisation, owner = member_organisation()
    return make_run(owner, version, [make_ready_document(organisation, owner, (INVENTORY,))])


def pending_rationale() -> Proposal:
    """One asked for on a run whose own job has ended, so that no later ranking replaces it."""
    run, owner = ranked_run()
    run_queued_jobs()
    proposal = proposal_of(run, INVENTORY)
    rationale.request(proposal, owner)
    return proposal


def test_a_document_whose_worker_died_is_embedded_by_a_later_sweep() -> None:
    _, document = organisation_with_document(2)
    defer_document_embedding()
    (job,) = queued_jobs(EMBED_DOCUMENT_TASK)
    start_on_dead_worker(job)

    sweep_and_work()

    assert fully_embedded(document, space())
    assert [job.status for job in queued_jobs(EMBED_DOCUMENT_TASK)] == ["succeeded"]


def test_a_second_job_waiting_behind_a_dead_one_does_not_keep_the_document_from_embedding() -> None:
    """The state a queue may hold from before the sweep recovered jobs."""
    _, document = organisation_with_document(2)
    defer_document_embedding()
    (dead,) = queued_jobs(EMBED_DOCUMENT_TASK)
    start_on_dead_worker(dead)
    app.configure_task(
        EMBED_DOCUMENT_TASK, allow_unknown=False, lock=dead.lock, queueing_lock=dead.lock
    ).defer(**dead.args)

    sweep_and_work()

    assert fully_embedded(document, space())


def test_a_run_whose_worker_died_is_ranked_by_a_later_sweep() -> None:
    run = queued_run()
    (job,) = queued_jobs(ASSESS_TASK)
    start_on_dead_worker(job)

    sweep_and_work()

    run.refresh_from_db()
    assert run.state == RunState.READY
    assert proposals_of(run) != []


def test_a_job_of_a_worker_with_an_old_heartbeat_is_taken_up_again() -> None:
    queued_run()
    (job,) = queued_jobs(ASSESS_TASK)
    start_on_live_worker(job)
    with connection.cursor() as cursor:
        cursor.execute("UPDATE procrastinate_workers SET last_heartbeat = now() - interval '31 s'")

    recover_dead_jobs()

    (job,) = queued_jobs(ASSESS_TASK)
    assert (job.status, job.attempts) == ("todo", 1)


def test_a_slow_job_on_a_live_worker_is_neither_queued_again_nor_doubled() -> None:
    queue_assessment(pending_rationale().run)
    organisation_with_document(1)
    defer_document_embedding()
    names = (ASSESS_TASK, EXPLAIN_TASK, EMBED_DOCUMENT_TASK)

    def unfinished() -> list[tuple[int, str]]:
        jobs = [job for name in names for job in queued_jobs(name)]
        return [(job.pk, job.status) for job in jobs if job.status != "succeeded"]

    jobs = [job for name in names for job in queued_jobs(name) if job.status == "todo"]
    for job in jobs:
        start_on_live_worker(job)

    sweep_and_work()

    assert len(jobs) == 3
    assert unfinished() == [(job.pk, "doing") for job in jobs]


def test_a_run_whose_job_kills_every_worker_fails_with_a_reason_on_its_page(
    client: Client,
) -> None:
    run = queued_run()
    logged_in_member(client, run.organisation, Role.REVIEWER)

    die_at_every_attempt(ASSESS_TASK)
    sweep_and_work()

    run.refresh_from_db()
    (job,) = queued_jobs(ASSESS_TASK)
    page = client.get(reverse("matching:run", args=[run.public_id])).content.decode()
    assert (run.state, job.status) == (RunState.FAILED, "failed")
    assert GIVEN_UP in page


def test_a_run_ranked_before_its_worker_died_stays_ready_when_its_job_is_given_up() -> None:
    run = queued_run()
    assess(run.pk, run.organisation_id)

    die_at_every_attempt(ASSESS_TASK)

    run.refresh_from_db()
    assert (run.state, run.failure_reason) == (RunState.READY, "")


def test_a_document_whose_job_kills_every_worker_waits_for_a_person_to_ask_again(
    client: Client,
) -> None:
    published_version()
    organisation, document = organisation_with_document(2)
    logged_in_member(client, organisation, Role.REVIEWER)
    defer_document_embedding()
    embed_again = reverse("matching:retry-embedding", args=[document.public_id])

    die_at_every_attempt(EMBED_DOCUMENT_TASK)
    sweep_and_work()
    given_up = client.get(START).content.decode()
    embedded_by_itself = fully_embedded(document, space())
    client.post(embed_again)
    client.post(embed_again)
    asked = client.get(START).content.decode()
    run_queued_jobs()

    assert GIVEN_UP in given_up
    assert embed_again in given_up
    assert not embedded_by_itself
    assert GIVEN_UP not in asked
    assert [job.status for job in queued_jobs(EMBED_DOCUMENT_TASK)] == ["failed", "succeeded"]
    assert "Embedded: 2 passages." in client.get(START).content.decode()


def test_the_sweep_run_by_the_worker_gives_up_a_job_at_its_last_attempt() -> None:
    """The worker's own connection must not wait for the rows the sweep has locked."""
    run = queued_run()
    for attempt in range(MAX_ATTEMPTS):
        (job,) = queued_jobs(ASSESS_TASK)
        start_on_dead_worker(job)
        if attempt < MAX_ATTEMPTS - 1:
            recover_dead_jobs()

    sweep_and_work()

    run.refresh_from_db()
    assert run.state == RunState.FAILED


def test_a_rationale_whose_worker_died_mid_call_is_written_by_a_later_sweep() -> None:
    proposal = pending_rationale()
    (job,) = queued_jobs(EXPLAIN_TASK)
    start_on_dead_worker(job)

    sweep_and_work()

    written = latest_rationale(proposal)
    assert written is not None
    assert written.state == RationaleState.READY


def test_a_rationale_whose_job_kills_every_worker_fails_and_can_be_asked_for_again() -> None:
    proposal = pending_rationale()

    die_at_every_attempt(EXPLAIN_TASK)

    failed = latest_rationale(proposal)
    assert failed is not None
    assert failed.state == RationaleState.FAILED
    assert GIVEN_UP in failed.failure_reason
    rationale.request(proposal, proposal.run.started_by)
    run_queued_jobs()
    written = latest_rationale(proposal)
    assert written is not None
    assert written.state == RationaleState.READY


def test_a_job_whose_document_was_deleted_does_not_stop_the_recovery_of_the_others() -> None:
    _, document = organisation_with_document(1)
    defer_document_embedding()
    document.passages.for_organisation(document.organisation).delete()
    document.delete()
    run = queued_run()

    for _attempt in range(MAX_ATTEMPTS):
        for name in (EMBED_DOCUMENT_TASK, ASSESS_TASK):
            (job,) = queued_jobs(name)
            start_on_dead_worker(job)
        recover_dead_jobs()

    run.refresh_from_db()
    assert run.state == RunState.FAILED
