"""The worker's jobs for documents. Each takes ids, never model instances, and re-resolves them
(docs/ARCHITECTURE.md section 5), and runs with the audit origin `worker` declared
(`kanon.audit.origins`); the work itself is in `kanon.documents.services`."""

from django.db import OperationalError
from procrastinate import RetryStrategy
from procrastinate.contrib.django import app

from kanon.audit.origins import Origin, declared_origin
from kanon.documents.errors import DocumentNotFoundError
from kanon.documents.selectors import INGEST_TASK
from kanon.documents.services.ingest import (
    ingest,
    internal_failure_reason,
    record_failure,
)

# Retried only when the database failed in a way that may pass: a lost connection, a deadlock,
# a serialisation failure, all `OperationalError`. Another database error comes from the data
# (a `DataError` such as text PostgreSQL cannot store) or from Kanon's own queries, and
# fails the same way on every attempt, so it fails the document like any other defect below.
# A file that cannot be read is not retried: `ingest` records why and returns, so no parse
# error reaches the worker.
INGEST_RETRY = RetryStrategy(
    max_attempts=5, exponential_wait=2, retry_exceptions=[OperationalError]
)


@app.task(name=INGEST_TASK, retry=INGEST_RETRY)
def ingest_document(document_id: int, organisation_id: int) -> None:
    with declared_origin(Origin.WORKER):
        try:
            ingest(document_id, organisation_id)
        except (OperationalError, DocumentNotFoundError):
            raise
        except Exception:
            # The task boundary (docs/ARCHITECTURE.md section 8): a defect in Kanon must not leave
            # the document `parsing` for ever. Re-raised, the error fails the job, and the worker
            # logs it with its traceback under the job's id.
            record_failure(document_id, organisation_id, internal_failure_reason())
            raise
