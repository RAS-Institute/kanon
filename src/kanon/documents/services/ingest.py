"""Ingestion: read a stored document into passages, and queue that work.

Passages are derived data (docs/ARCHITECTURE.md section 4): they are cut from the stored file by a
parser and the chunker, and never edited. The passages cut under one pair of versions are a
generation (`models.PassageGeneration`). Reading a document under a new parser or chunker version
adds a generation and makes it current; the earlier ones stay, because proposals, and
the review decisions on them, point at their passages. Reading it under the versions of its current
generation keeps that generation, ids included, without parsing the file again.

A reading that fails leaves every passage as it was. A document with a current generation stays
`ready` on it, and its page and an audit event say the reading failed and why; a document with
none ends `failed`. That holds for every failure: a file that cannot be parsed, a parse that
runs out of time or memory, a defect in Kanon, and a stored file that is missing or no longer
has its upload hash. The passages already stored were cut from the file while it still
had that hash, so they are still derived from the uploaded record and stay; the altered file
itself is neither read nor downloaded (`services.stored_file`).

The work runs in the worker (`kanon.documents.tasks`); this module also queues it, always inside
the transaction of the change that needs it, so a job never names a document that
was not committed and a committed document is never left without its job.
"""

from django.conf import settings
from django.db import transaction
from django.utils.translation import gettext as _
from procrastinate.contrib.django import app

from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.accounts.selectors import organisation_with_slug
from kanon.accounts.services import require_capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.documents.chunking import CHUNKER_VERSION, chunk
from kanon.documents.errors import (
    DocumentParseError,
    NotRetryableError,
    StoredFileAlteredError,
    StoredFileMissingError,
)
from kanon.documents.models import Document, Passage, PassageGeneration
from kanon.documents.parsing.blocks import ParsedBlock
from kanon.documents.parsing.registry import parser_version_for
from kanon.documents.parsing.timed import PARSE_TIMEOUT_SECONDS, parse_within
from kanon.documents.selectors import (
    INGEST_TASK,
    can_be_read_again,
    document_of_organisation,
    documents_of_organisation,
    passages_of_generation,
)
from kanon.documents.services.stored_file import read_intact
from kanon.documents.spans import spans_of


def queue_ingestion(document: Document) -> None:
    """Queue the document's ingestion; call inside the transaction that needs it. The job is
    deferred by name, which keeps services below tasks in the app's layers."""
    app.configure_task(INGEST_TASK, allow_unknown=False).defer(
        document_id=document.pk, organisation_id=document.organisation_id
    )


def ingest(document_id: int, organisation_id: int) -> None:
    """Make the passages cut by the current parser and chunker versions the document's current
    generation, cutting them unless they are there already.

    Ends with the document `ready` on that generation, or with the failure recorded by
    `record_failure`. Both ids are resolved again here: a document that is not the named
    organisation's is refused with `DocumentNotFoundError` and left untouched.
    """
    document = document_of_organisation(document_id, organisation_id)
    try:
        content = read_intact(document)
    except (StoredFileMissingError, StoredFileAlteredError) as error:
        record_failure(document_id, organisation_id, str(error))
        return
    generation = PassageGeneration(CHUNKER_VERSION, parser_version_for(document.media_type))
    if document.generation == generation:
        document.mark_ready(generation)
        return
    document.mark_parsing()
    try:
        blocks = _parse(document, content)
    except DocumentParseError as error:
        record_failure(document_id, organisation_id, str(error))
        return
    _store_generation(document, generation, blocks)


def record_failure(document_id: int, organisation_id: int, reason: str) -> None:
    """Record that the document's latest reading failed, with `reason`, which its page shows.

    No passage changes. A document with a current generation stays `ready` on it, and the
    failure is also recorded as an audit event; one without ends `failed`.
    """
    document = document_of_organisation(document_id, organisation_id)
    generation = document.generation
    if generation is None:
        document.mark_failed(reason)
        return
    with transaction.atomic():
        document.mark_reading_failed_on(generation, reason)
        audit.record(
            None,
            actions.DOCUMENT_READING_FAILED,
            document,
            {
                "reason": reason,
                "chunker_version": generation.chunker_version,
                "parser_version": generation.parser_version,
            },
            document.organisation,
        )


def internal_failure_reason() -> str:
    """The reason shown when ingestion stopped on a defect in Kanon rather than in the file."""
    return _(
        "Kanon could not read this document because of a fault in Kanon itself, not in the "
        "file. Try again; if it fails again, ask your administrator, who can find the details "
        "in the worker's log."
    )


def retry_ingestion(document: Document, actor: User) -> None:
    """Queue the document's ingestion again, at a person's request, when its reading failed or
    stopped without an outcome (`selectors.can_be_read_again`)."""
    require_capability(actor, document.organisation, Capability.UPLOAD)
    if not can_be_read_again(document):
        raise NotRetryableError
    with transaction.atomic():
        _queue_again(document)


def reingest_organisation(organisation_slug: str) -> int:
    """Queue every document of the organisation for ingestion again; returns how many.

    For an operator after a chunker or parser upgrade: each document gets a generation of
    passages cut by the current versions, and keeps its earlier ones. A document whose current
    generation the current versions cut keeps it (`ingest`).
    """
    documents = list(documents_of_organisation(organisation_with_slug(organisation_slug)))
    with transaction.atomic():
        for document in documents:
            _queue_again(document)
    return len(documents)


def _queue_again(document: Document) -> None:
    document.mark_uploaded()
    queue_ingestion(document)


def _parse(document: Document, content: bytes) -> list[ParsedBlock]:
    return parse_within(
        document.media_type,
        content,
        PARSE_TIMEOUT_SECONDS,
        settings.KANON_PARSE_MEMORY_LIMIT_BYTES,
    )


def _store_generation(
    document: Document, generation: PassageGeneration, blocks: list[ParsedBlock]
) -> None:
    """Store `generation`'s passages unless they are stored already, and make it the document's
    current generation, in one transaction. Other generations are left as they are."""
    drafts = chunk(blocks)
    passages = [
        Passage(
            organisation_id=document.organisation_id,
            document=document,
            chunker_version=generation.chunker_version,
            parser_version=generation.parser_version,
            ordinal=draft.ordinal,
            text=draft.text,
            locator={
                "page_start": draft.page_start,
                "page_end": draft.page_end,
                "heading_path": list(draft.heading_path),
            },
            char_start=span.char_start,
            char_end=span.char_end,
            text_hash=draft.text_hash,
        )
        for draft, span in zip(drafts, spans_of(drafts, blocks), strict=True)
    ]
    with transaction.atomic():
        # Locks the row, so that two runs for one document store a generation once. A
        # generation already stored was cut from the same file by the same versions, so it is
        # these passages and keeps its ids.
        Document.objects.for_organisation(document.organisation).select_for_update().get(
            pk=document.pk
        )
        if not passages_of_generation(document, generation).exists():
            Passage.objects.bulk_create(passages)
        document.mark_ready(generation)
