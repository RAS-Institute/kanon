"""`create_gold_set`: fix the requirements and the documents that people will label."""

from collections.abc import Sequence

from django.db import transaction

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.catalogue.models import CatalogueVersion
from kanon.catalogue.selectors import published_versions
from kanon.documents.models import Document
from kanon.evaluation.errors import (
    CatalogueVersionNotPublishedError,
    DocumentNotReadyError,
    NoDocumentsError,
)
from kanon.evaluation.models import GoldSet, GoldSetDocument
from kanon.evaluation.selectors import documents_to_label
from kanon.evaluation.services.access import require_evaluation


def create_gold_set(
    organisation: Organisation,
    actor: User,
    name: str,
    catalogue_version: CatalogueVersion,
    documents: Sequence[Document],
) -> GoldSet:
    """Create an open gold set with no label in it."""
    gold_set = GoldSet(organisation=organisation, name=name, catalogue_version=catalogue_version)
    return store_gold_set(gold_set, actor, documents)


def store_gold_set(gold_set: GoldSet, actor: User, documents: Sequence[Document]) -> GoldSet:
    """Store a new gold set, not saved yet, with these documents. Whatever it records must be on
    it now: the database refuses any later change but its freezing.

    Refused unless this is an evaluation organisation, the actor may start runs in it, the
    catalogue version is published and each document is the organisation's and ready. The set
    keeps each document's current passage generation (`GoldSetDocument`)."""
    organisation, catalogue_version = gold_set.organisation, gold_set.catalogue_version
    require_evaluation(actor, organisation, Capability.RUN_ASSESSMENT)
    if not published_versions().filter(pk=catalogue_version.pk).exists():
        raise CatalogueVersionNotPublishedError(str(catalogue_version))
    chosen = _ready(organisation, {document.pk for document in documents})
    with transaction.atomic():
        gold_set.document_count = len(chosen)
        gold_set.save()
        GoldSetDocument.objects.bulk_create(
            GoldSetDocument(
                organisation=organisation,
                gold_set=gold_set,
                document=document,
                chunker_version=document.chunker_version,
                parser_version=document.parser_version,
            )
            for document in chosen
        )
        audit.record(
            actor,
            actions.GOLD_SET_CREATED,
            gold_set,
            {
                "catalogue_version_id": catalogue_version.pk,
                "document_ids": [document.pk for document in chosen],
            },
            organisation,
        )
    return gold_set


def _ready(organisation: Organisation, document_ids: set[int]) -> list[Document]:
    """The documents, read again within the organisation, in id order; another organisation's
    is refused as one that does not exist (docs/ARCHITECTURE.md section 5)."""
    if not document_ids:
        raise NoDocumentsError
    found = list(documents_to_label(organisation).filter(pk__in=document_ids).order_by("id"))
    if len(found) < len(document_ids):
        raise DocumentNotReadyError
    return found
