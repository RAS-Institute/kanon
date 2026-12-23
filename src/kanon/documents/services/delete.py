"""`delete`: remove a document's file and its row, and everything derived from it."""

from django.db import transaction

from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.documents import storage
from kanon.documents.models import Document


def delete(document: Document, actor: User) -> None:
    """Delete the file, then the row; passages (and later embeddings and proposals) cascade.

    The file goes first: were the row deleted first and the file's removal then to fail, the file
    would stay on disk with nothing left to find it by. The other way round, a failed row deletion
    leaves a row whose file is gone, and deleting it again succeeds, because a missing file is not
    an error. The audit event keeps the hash and size only, never the title or the file name
    (docs/ARCHITECTURE.md section 10).
    """
    organisation = document.organisation
    require_capability(actor, organisation, Capability.UPLOAD)
    storage.remove(organisation, document.storage_name)
    with transaction.atomic():
        audit.record(
            actor,
            actions.DOCUMENT_DELETED,
            document,
            {"sha256": document.sha256, "size_bytes": document.size_bytes},
            organisation,
        )
        document.delete()
