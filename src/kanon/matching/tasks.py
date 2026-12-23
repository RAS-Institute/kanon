"""The worker's jobs for matching. Each takes ids, never model instances, and re-resolves them
(docs/ARCHITECTURE.md section 5), and runs with the audit origin `worker` declared
(`kanon.audit.origins`); the work itself is in `kanon.matching.services`."""

from django.db import OperationalError
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from kanon.ai.errors import ProviderUnavailableError
from kanon.audit.origins import Origin, declared_origin
from kanon.documents.errors import DocumentNotFoundError
from kanon.matching.errors import (
    EmbeddingSpaceNotFoundError,
    RunHasDecisionsError,
    RunNotFoundError,
)
from kanon.matching.services.assess import (
    ASSESS_TASK,
    assess,
    failure_reason,
    record_run_failure,
)
from kanon.matching.services.embed import (
    EMBED_DOCUMENT_TASK,
    defer_document_embedding,
    embed_document,
    embedding_failure_reason,
    record_embedding_failure,
)
from kanon.matching.services.rationale import (
    EXPLAIN_TASK,
    fault_reason,
    generate_for,
    record_rationale_failure,
)
from kanon.matching.services.recover import recover_dead_jobs

# Retried when the database or the provider failed in a way that may pass. A job retried, or
# run again by the sweep, stores only what is still missing. Not retried: a profile that is no
# longer active (`ProfileNotActiveError`), whose space the sweep no longer serves, and a job
# that names what does not exist.
EMBED_RETRY = RetryStrategy(
    max_attempts=3,
    exponential_wait=10,
    retry_exceptions=[OperationalError, ProviderUnavailableError],
)


@app.task(name=EMBED_DOCUMENT_TASK, retry=EMBED_RETRY)
def embed_document_job(document_id: int, organisation_id: int, space_id: int) -> None:
    with declared_origin(Origin.WORKER):
        try:
            embed_document(document_id, organisation_id, space_id)
        except (DocumentNotFoundError, EmbeddingSpaceNotFoundError):
            # The job names what does not exist, so there is nothing to record a failure on.
            raise
        except Exception as error:
            # The task boundary (docs/ARCHITECTURE.md section 8): the start-run page says why the
            # document is not embedded. Re-raised, the error fails the job, or retries it when it
            # may pass, and the worker logs it under the job's id.
            reason = embedding_failure_reason(error)
            record_embedding_failure(document_id, organisation_id, space_id, reason)
            raise


# Every five minutes: a document read since waits at most that long for its embedding to be
# queued, and a provider that is down is asked again at most that often per document. A job
# whose worker died is taken up again, or given up, before new ones are queued.
@app.periodic(cron="*/5 * * * *")
@app.task(name="matching.sweep_embeddings")
def sweep_embeddings(timestamp: int) -> None:  # noqa: ARG001 -- Procrastinate passes each periodic job the time it was due
    with declared_origin(Origin.WORKER):
        recover_dead_jobs()
        defer_document_embedding()


# Retried on the same failures as the embedding jobs; a retry ranks the run again from its
# frozen inputs and replaces what an earlier attempt stored.
@app.task(name=ASSESS_TASK, retry=EMBED_RETRY)
def assess_job(run_id: int, organisation_id: int) -> None:
    with declared_origin(Origin.WORKER):
        try:
            assess(run_id, organisation_id)
        except (RunNotFoundError, RunHasDecisionsError):
            # Nothing was changed: a run with decisions stays as its reviewers left it.
            raise
        except Exception as error:
            # The task boundary (docs/ARCHITECTURE.md section 8): an error never leaves a run
            # `running` for ever; when the worker dies instead, the sweep recovers the job.
            # Re-raised, the error fails the job, or retries it when it may pass (a retry sets the
            # run running again), and the worker logs it under the job's id.
            record_run_failure(run_id, organisation_id, failure_reason(error))
            raise


# Not retried: the gateway already retries the call within its limits, and a failure leaves the
# rationale `failed`, from which the person can ask again.
@app.task(name=EXPLAIN_TASK)
def explain_job(proposal_id: int, organisation_id: int, actor_id: int) -> None:
    with declared_origin(Origin.WORKER):
        try:
            generate_for(proposal_id, organisation_id, actor_id)
        except Exception:
            # The task boundary (docs/ARCHITECTURE.md section 8): an error never leaves a rationale
            # `pending` for ever; when the worker dies instead, the sweep recovers the job.
            # Re-raised, the error fails the job, and the worker logs it.
            record_rationale_failure(proposal_id, organisation_id, fault_reason())
            raise
