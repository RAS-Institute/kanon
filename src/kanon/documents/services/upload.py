"""`upload`: store one file, create its document in state `uploaded` and queue its ingestion."""

from pathlib import PurePath

from django.conf import settings
from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from psycopg.errors import UniqueViolation

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.documents import storage, validation
from kanon.documents.errors import DocumentLimitReachedError, DuplicateDocumentError
from kanon.documents.models import UNIQUE_CONTENT_CONSTRAINT, Document
from kanon.documents.selectors import documents_of_organisation
from kanon.documents.services.ingest import queue_ingestion


def upload(
    organisation: Organisation, actor: User, file: UploadedFile, title: str, language: str | None
) -> Document:
    """Validate the file, store it under a random name and create its document.

    An empty `title` takes the file's name without its extension. The same content can be
    uploaded once per organisation: a second copy is refused with the first one's title, also
    when both are uploaded at the same moment. The ingestion job is queued in the transaction
    that creates the row, so it exists exactly when the row is committed.
    """
    require_capability(actor, organisation, Capability.UPLOAD)
    media_type = validation.identify(file)
    _refuse_when_full(organisation)
    filename = file.name or ""
    stored = storage.store(organisation, file.chunks())
    try:
        with transaction.atomic():
            _refuse_duplicate(organisation, stored.sha256)
            document = Document.objects.create(
                organisation=organisation,
                title=title.strip() or PurePath(filename).stem,
                original_filename=filename,
                media_type=media_type,
                size_bytes=stored.size_bytes,
                sha256=stored.sha256,
                storage_name=stored.storage_name,
                language=language or None,
                uploaded_by=actor,
            )
            audit.record(
                actor,
                actions.DOCUMENT_UPLOADED,
                document,
                {
                    "sha256": stored.sha256,
                    "size_bytes": stored.size_bytes,
                    "media_type": media_type,
                },
                organisation,
            )
            queue_ingestion(document)
    except BaseException as error:
        # The row was not created, so nothing would ever point at the file.
        storage.remove(organisation, stored.storage_name)
        if _is_duplicate_content(error):
            # A concurrent upload of the same file committed between the check and the insert.
            _refuse_duplicate(organisation, stored.sha256)
        raise
    return document


def _refuse_when_full(organisation: Organisation) -> None:
    limit = settings.KANON_MAX_DOCUMENTS_PER_ORGANISATION
    if documents_of_organisation(organisation).count() >= limit:
        raise DocumentLimitReachedError(limit)


def _is_duplicate_content(error: BaseException) -> bool:
    cause = error.__cause__
    return (
        isinstance(error, IntegrityError)
        and isinstance(cause, UniqueViolation)
        and cause.diag.constraint_name == UNIQUE_CONTENT_CONSTRAINT
    )


def _refuse_duplicate(organisation: Organisation, sha256: str) -> None:
    existing = documents_of_organisation(organisation).filter(sha256=sha256).first()
    if existing is not None:
        raise DuplicateDocumentError(existing.title)
