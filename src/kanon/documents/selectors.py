"""Read queries over documents, shared by views and services."""

from datetime import timedelta
from typing import Final

from django.db.models import Q, QuerySet
from django.db.models.functions import Now
from procrastinate.contrib.django.models import ProcrastinateJob, ProcrastinateWorker

from kanon.accounts.models import Organisation
from kanon.accounts.scoping import OrganisationScopedQuerySet
from kanon.documents.errors import DocumentNotFoundError
from kanon.documents.models import Document, MediaType, Passage, PassageGeneration
from kanon.documents.parsing.registry import parser_version_for

# The name the worker knows the ingestion job by; `kanon.documents.tasks` registers it and
# `services.ingest` defers it. A stored job carries this name, so it is never renamed while jobs
# may be queued.
INGEST_TASK: Final = "documents.ingest"

# Procrastinate's own test for a stalled worker: no heartbeat for this long (its worker's
# `stalled_worker_timeout`, whose default Kanon keeps).
_WORKER_STALLED_AFTER: Final = timedelta(seconds=30)


def documents_of_organisation(organisation: Organisation) -> OrganisationScopedQuerySet[Document]:
    """The organisation's documents, newest first. Look up a document by `public_id` on this
    queryset, so that another organisation's identifier finds nothing (docs/ARCHITECTURE.md
    section 5)."""
    return Document.objects.for_organisation(organisation).order_by("-id")


def document_of_organisation(document_id: int, organisation_id: int) -> Document:
    """The document, resolved again within the organisation a job was handed: raise
    `DocumentNotFoundError` when it is not that organisation's (docs/ARCHITECTURE.md section 5)."""
    document = Document.objects.for_organisation_id(organisation_id).filter(pk=document_id).first()
    if document is None:
        raise DocumentNotFoundError(document_id, organisation_id)
    return document


def passages_of_document(document: Document) -> OrganisationScopedQuerySet[Passage]:
    """The passages of the document's current generation in reading order, scoped to the
    document's organisation; none while it has no generation. Earlier generations are kept for
    what was built on them and shown nowhere."""
    generation = document.generation
    if generation is None:
        return Passage.objects.for_organisation(document.organisation).none()
    return passages_of_generation(document, generation)


def passages_of_generation(
    document: Document, generation: PassageGeneration
) -> OrganisationScopedQuerySet[Passage]:
    """The passages of one generation of the document, in reading order."""
    return (
        Passage.objects.for_organisation(document.organisation)
        .filter(
            document=document,
            chunker_version=generation.chunker_version,
            parser_version=generation.parser_version,
        )
        .order_by("ordinal")
    )


def parser_versions() -> dict[str, str]:
    """The version of the parser of each media type Kanon reads, by media type: with the
    chunker version, what a reading by this Kanon would cut (an embedding space records it)."""
    return {media_type: parser_version_for(media_type) for media_type in MediaType.values}


def can_be_read_again(document: Document) -> bool:
    """Whether a person may queue the document's reading again: its latest reading failed
    (whether or not an earlier generation stays current), or it stopped without an outcome.

    A reading stops without an outcome when the worker running it dies (a restart, the
    machine's OOM killer) or its job gives up on database errors: the document stays
    `uploaded` or `parsing`, and Procrastinate does not run that job again by itself.
    """
    return document.latest_reading_failed or (
        document.in_progress and not _reading_is_queued(document)
    )


def live_workers() -> "QuerySet[ProcrastinateWorker]":
    """The workers with a current heartbeat: the one statement of when a worker is alive. A job
    left `doing` by any other worker, or by one Procrastinate has since pruned, does not
    finish."""
    return ProcrastinateWorker.objects.filter(last_heartbeat__gte=Now() - _WORKER_STALLED_AFTER)


def _reading_is_queued(document: Document) -> bool:
    """Whether a job to read the document waits, or runs on a worker that is still alive."""
    return ProcrastinateJob.objects.filter(
        Q(status="todo") | Q(status="doing", worker__in=live_workers()),
        task_name=INGEST_TASK,
        args__document_id=document.pk,
        args__organisation_id=document.organisation_id,
    ).exists()
