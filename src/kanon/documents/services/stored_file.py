"""A document's stored file, checked against the SHA-256 it was uploaded with before it is used.

The uploaded file is the record of origin, and `Document.sha256` its identity: passages, and
later embeddings, proposals and reports, are derived from it and cite that hash (constraints 7
and 9). A file that no longer has the hash is not that record, so it is neither read into
passages nor downloaded as the document. Each refusal leaves an audit event with the
upload hash and what was found instead: the stored file's hash, or its size where it was larger
than the upload and so not read to its end. An operator can see the file was altered and when.
"""

import hashlib
import os
from collections.abc import Mapping
from enum import StrEnum
from io import BufferedReader
from typing import NoReturn

from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.documents import storage
from kanon.documents.errors import StoredFileAlteredError
from kanon.documents.models import Document


class FileUse(StrEnum):
    """What the stored file was about to be used for when its hash was checked."""

    INGESTION = "ingestion"
    DOWNLOAD = "download"


def read_intact(document: Document) -> bytes:
    """The stored file's bytes, once their hash is checked; for ingestion, which runs with no
    actor. Refuses with `StoredFileAlteredError` unless they have the upload hash; a missing
    file raises `StoredFileMissingError`.

    The bytes hashed are the bytes returned, read once, and the parser is given them: a file
    replaced after the check is not what is parsed. They are held in memory, so at
    most one byte more than the upload had is read: a longer file is not the upload."""
    with storage.open_stored(document.organisation, document.storage_name) as stream:
        content = stream.read(document.size_bytes + 1)
        stored_size_bytes = os.fstat(stream.fileno()).st_size
    if len(content) > document.size_bytes:
        found = {"size_bytes": document.size_bytes, "stored_size_bytes": stored_size_bytes}
        _refuse(document, None, found, FileUse.INGESTION)
    stored_sha256 = hashlib.sha256(content).hexdigest()
    if stored_sha256 != document.sha256:
        _refuse(document, None, {"stored_sha256": stored_sha256}, FileUse.INGESTION)
    return content


def open_intact(document: Document, actor: User) -> BufferedReader:
    """The stored file, open for download at its start, once its hash is checked.

    The file is hashed through the handle that is returned, so the bytes checked are the bytes
    served, even if the file is replaced in between. The caller closes it.
    """
    require_capability(actor, document.organisation, Capability.READ)
    stream = storage.open_stored(document.organisation, document.storage_name)
    try:
        stored_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        if stored_sha256 != document.sha256:
            _refuse(document, actor, {"stored_sha256": stored_sha256}, FileUse.DOWNLOAD)
        stream.seek(0)
    except BaseException:
        stream.close()
        raise
    return stream


def _refuse(
    document: Document, actor: User | None, found: Mapping[str, str | int], use: FileUse
) -> NoReturn:
    audit.record(
        actor,
        actions.DOCUMENT_FILE_ALTERED,
        document,
        {"sha256": document.sha256, **found, "use": use.value},
        document.organisation,
    )
    raise StoredFileAlteredError
