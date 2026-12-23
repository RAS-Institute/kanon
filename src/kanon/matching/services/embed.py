"""Embedding jobs: the vectors of passages and of catalogue records in one embedding space.

Vectors are derived data (docs/ARCHITECTURE.md section 4): each job stores only what is missing from
its space, so it is idempotent, and deleting the vectors and running the jobs again rebuilds them.

Each gateway call names the profile identity the space recorded.
When the active embed profile changed since the space was made, the gateway refuses the call
with `ProfileNotActiveError`, the job stops, and nothing of that batch is stored: no vector of
another profile ever enters the space. A space made under an earlier rule for the text sent to
the model takes no new vector either (`EmbeddingSpaceClosedError`). Each batch is stored in its
own transaction, after its call returns, so a failure keeps the batches stored before it and a
later run continues.

An attempt that fails leaves an `EmbeddingFailure`, which the start-run page shows, unless its
space takes no new vector; the attempt that succeeds deletes it.

`documents` does not start embedding: a periodic job sweeps for ready
documents with passages missing from the current space and defers `embed_document` for each.
"""

import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from django.db import transaction
from django.utils.translation import gettext as _
from procrastinate.contrib.django import app
from procrastinate.contrib.django.models import ProcrastinateJob
from procrastinate.exceptions import AlreadyEnqueued

from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.ai import gateway
from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    NationalProvision,
    RecordType,
    Requirement,
)
from kanon.documents.models import Document
from kanon.documents.selectors import document_of_organisation
from kanon.matching.errors import (
    CatalogueVersionNotFoundError,
    EmbeddingSpaceClosedError,
    EmbeddingSpaceNotFoundError,
    NoEmbeddingModelError,
    shown_reason,
)
from kanon.matching.models import (
    CatalogueEmbedding,
    EmbeddingFailure,
    EmbeddingSpace,
    PassageEmbedding,
)
from kanon.matching.selectors import documents_awaiting_embedding, passages_to_embed
from kanon.matching.spaces import current_space, embedded_text, takes_new_vectors

# The name the worker knows the job by; `kanon.matching.tasks` registers it. A stored job
# carries its name, so it is not renamed while jobs may be queued. The catalogue has no job of
# its own: `assess` embeds what its run needs before ranking.
EMBED_DOCUMENT_TASK: Final = "matching.embed_document"

# Texts per gateway call and per transaction. One call must end by the gateway's deadline for
# work (`kanon.ai.gateway`), and a failure loses at most one batch of work.
BATCH_SIZE: Final = 32


def embed_document(document_id: int, organisation_id: int, space_id: int) -> int:
    """Store a vector in the space for each passage of the document's current generation that
    has none, delete the failure of an earlier attempt, and return how many were stored.

    Both ids of the document are resolved again: a document that is not the named
    organisation's is refused with `DocumentNotFoundError` and nothing is stored. A document
    that is not ready, or whose current generation is not the space's, has nothing to embed."""
    document = document_of_organisation(document_id, organisation_id)
    space = _resolve_space(space_id)
    pending = passages_to_embed(document, space)
    _refuse_closed(space, pending)
    identity = space.expected_identity()
    stored = 0
    for batch in itertools.batched(pending, BATCH_SIZE, strict=False):
        vectors = gateway.embed_passages(
            identity, [embedded_text(passage.text) for passage in batch]
        )
        with transaction.atomic():
            PassageEmbedding.objects.bulk_create(
                PassageEmbedding(
                    organisation_id=document.organisation_id,
                    passage=passage,
                    space=space,
                    vector=vector,
                )
                for passage, vector in zip(batch, vectors, strict=True)
            )
        stored += len(batch)
    EmbeddingFailure.objects.for_organisation(document.organisation).filter(
        document=document, space=space
    ).delete()
    return stored


def record_embedding_failure(
    document_id: int, organisation_id: int, space_id: int, reason: str
) -> None:
    """Record why the attempt to embed the document failed; the sweep tries it again."""
    _store_failure(document_id, organisation_id, space_id, {"reason": reason, "given_up": False})


def give_up_embedding(document_id: int, organisation_id: int, space_id: int, reason: str) -> None:
    """Record why embedding the document failed; the sweep leaves it until a person asks for
    another attempt (`retry_embedding`)."""
    _store_failure(document_id, organisation_id, space_id, {"reason": reason, "given_up": True})


def _store_failure(
    document_id: int, organisation_id: int, space_id: int, failure: dict[str, object]
) -> None:
    """Store why the document is not embedded in the space. A space that takes no new vector is
    never current again, so no page would show the failure and no attempt would delete it: none
    is stored, and an earlier one goes. The sweep embeds the document in the current space."""
    space = _resolve_space(space_id)
    with transaction.atomic():
        document = (
            Document.objects.for_organisation_id(organisation_id)
            .select_for_update(no_key=True)
            .filter(pk=document_id)
            .first()
        )
        if document is None:
            # Deleted while it was being embedded: there is nothing left to say it about.
            return
        failures = EmbeddingFailure.objects.for_organisation(document.organisation)
        if not takes_new_vectors(space):
            failures.filter(document=document, space=space).delete()
            return
        failures.update_or_create(
            organisation=document.organisation, document=document, space=space, defaults=failure
        )


def embedding_failure_reason(error: Exception) -> str:
    """The reason a person is shown for an attempt stopped by `error`."""
    return shown_reason(
        error,
        _(
            "Kanon could not embed this document because of a fault in Kanon itself. If this "
            "stays, ask your administrator, who can find the details in the worker's log."
        ),
    )


def retry_embedding(document: Document, actor: User) -> None:
    """Queue the document's embedding in the current space again, at a person's request, after
    Kanon gave up on it. Nothing changes when it has not: the sweep tries it by itself.

    Refused unless the actor may start runs in the organisation, which is what the page that
    offers this is for."""
    organisation = document.organisation
    require_capability(actor, organisation, Capability.RUN_ASSESSMENT)
    space = current_space()
    if space is None:
        raise NoEmbeddingModelError
    with transaction.atomic():
        given_up, _by_model = (
            EmbeddingFailure.objects.for_organisation(organisation)
            .filter(document=document, space=space, given_up=True)
            .delete()
        )
        if given_up:
            _queue_embedding(document.pk, organisation.pk, space)


def defer_document_embedding() -> int:
    """Defer `embed_document` in the current space for each ready document with passages
    missing from it, and return how many jobs were deferred; none while no embed profile is
    active. A document whose job waits or runs is skipped, so the sweep can run often. Skipping
    one that runs matters when its worker dies: a second job would count its attempts from zero
    (`kanon.matching.services.recover`)."""
    space = current_space()
    if space is None:
        return 0
    unfinished = set(
        ProcrastinateJob.objects.filter(
            task_name=EMBED_DOCUMENT_TASK, status__in=("todo", "doing")
        ).values_list("lock", flat=True)
    )
    return sum(
        _queue_embedding(document_id, organisation_id, space)
        for document_id, organisation_id in documents_awaiting_embedding(space)
        if _job_lock(document_id, space) not in unfinished
    )


def _job_lock(document_id: int, space: EmbeddingSpace) -> str:
    return f"{EMBED_DOCUMENT_TASK}:{space.pk}:{document_id}"


def _queue_embedding(document_id: int, organisation_id: int, space: EmbeddingSpace) -> bool:
    """Queue the document's job unless one waits already, and return whether it was queued. One
    job per document and space runs at a time, and at most one waits."""
    lock = _job_lock(document_id, space)
    try:
        # The savepoint keeps a refused insert from aborting the transaction around it.
        with transaction.atomic():
            app.configure_task(
                EMBED_DOCUMENT_TASK, allow_unknown=False, lock=lock, queueing_lock=lock
            ).defer(document_id=document_id, organisation_id=organisation_id, space_id=space.pk)
    except AlreadyEnqueued:
        return False
    return True


@dataclass(frozen=True)
class _Record:
    """A catalogue record's verbatim text, as embedded (`embedded_text`)."""

    record_type: RecordType
    record_id: int
    content_hash: str
    text: str

    @property
    def vector_key(self) -> tuple[str, str]:
        """Records with equal keys have the same `text`, so the same vector in a space."""
        return (self.record_type, self.content_hash)


def embed_catalogue(version_id: int, space_id: int) -> int:
    """Store in the space, embedded as queries, the verbatim text of each requirement, evidence
    example and national provision of the catalogue version (provisions of each of its national
    layers; a provision with no text has nothing to embed), and return how many were stored.

    A record whose vector in the space has its present content hash is skipped. A record whose
    content hash and type match a vector already in the space (the same text in another
    version) takes that vector without a model call."""
    version = CatalogueVersion.objects.filter(pk=version_id).first()
    if version is None:
        raise CatalogueVersionNotFoundError(version_id)
    space = _resolve_space(space_id)
    stored_hashes = {
        (record_type, record_id): content_hash
        for record_type, record_id, content_hash in CatalogueEmbedding.objects.filter(
            space=space
        ).values_list("record_type", "record_id", "content_hash")
    }
    pending = [
        record
        for record in _records_of(version)
        if stored_hashes.get((record.record_type, record.record_id)) != record.content_hash
    ]
    _refuse_closed(space, pending)
    known = _vectors_by_hash(space, pending)
    reused = [record for record in pending if record.vector_key in known]
    with transaction.atomic():
        _store(space, reused, [known[record.vector_key] for record in reused])
    identity = space.expected_identity()
    to_embed = [record for record in pending if record.vector_key not in known]
    for batch in itertools.batched(to_embed, BATCH_SIZE, strict=False):
        vectors = gateway.embed_queries(identity, [record.text for record in batch])
        with transaction.atomic():
            _store(space, batch, vectors)
    return len(pending)


def _records_of(version: CatalogueVersion) -> list[_Record]:
    requirements = Requirement.objects.filter(catalogue_version=version).order_by("position", "id")
    examples = EvidenceExample.objects.filter(requirement__catalogue_version=version).order_by(
        "requirement__position", "position", "id"
    )
    provisions = (
        NationalProvision.objects.filter(layer_version__catalogue_version=version)
        .exclude(text="")
        .order_by("layer_version_id", "position", "id")
    )
    rows: Iterable[Requirement | EvidenceExample | NationalProvision] = itertools.chain(
        requirements, examples, provisions
    )
    return [
        _Record(row.record_type, row.pk, row.content_hash, embedded_text(row.text)) for row in rows
    ]


def _vectors_by_hash(
    space: EmbeddingSpace, records: Sequence[_Record]
) -> dict[tuple[str, str], object]:
    """The vector already in the space for each (record type, content hash) of the records."""
    hashes = {record.content_hash for record in records}
    rows = CatalogueEmbedding.objects.filter(space=space, content_hash__in=hashes).order_by("id")
    return {(row.record_type, row.content_hash): row.vector for row in rows}


def _store(space: EmbeddingSpace, records: Sequence[_Record], vectors: Sequence[object]) -> None:
    for record, vector in zip(records, vectors, strict=True):
        CatalogueEmbedding.objects.update_or_create(
            space=space,
            record_type=record.record_type,
            record_id=record.record_id,
            defaults={"content_hash": record.content_hash, "vector": vector},
        )


def _refuse_closed(space: EmbeddingSpace, pending: Sequence[object]) -> None:
    """Refuse to add what is `pending` to a space made under an earlier text rule. With nothing
    to add, its vectors are complete and still rank the runs created on it."""
    if pending and not takes_new_vectors(space):
        raise EmbeddingSpaceClosedError


def _resolve_space(space_id: int) -> EmbeddingSpace:
    space = EmbeddingSpace.objects.filter(pk=space_id).first()
    if space is None:
        raise EmbeddingSpaceNotFoundError(space_id)
    return space
