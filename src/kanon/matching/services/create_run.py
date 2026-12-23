"""`create_run`: freeze an assessment run's inputs and queue its job."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from django.db import transaction

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.catalogue.models import CatalogueVersion, NationalLayerVersion, VersionState
from kanon.catalogue.selectors import published_layers
from kanon.documents.errors import DocumentNotFoundError
from kanon.documents.models import Document
from kanon.documents.selectors import documents_of_organisation
from kanon.matching.errors import (
    CatalogueVersionNotPublishedError,
    DocumentNotEmbeddedError,
    NoDocumentsError,
    NoEmbeddingModelError,
    NoPublishedLayerError,
)
from kanon.matching.models import AssessmentRun, EmbeddingSpace, RunDocument
from kanon.matching.parameters import RunParameters
from kanon.matching.selectors import fully_embedded
from kanon.matching.services.assess import queue_assessment
from kanon.matching.spaces import current_space


@dataclass(frozen=True)
class RunInputs:
    """What a person chooses for a run, as `ProfileDetails` holds what
    they enter for a model profile."""

    name: str
    catalogue_version: CatalogueVersion
    member_states: Sequence[str]
    documents: Sequence[Document]


def create_run(organisation: Organisation, actor: User, inputs: RunInputs) -> AssessmentRun:
    """Create a run of the organisation's documents against the catalogue version and the
    chosen Member States' national layers, and queue its job in the same transaction.

    Refused unless the actor may start runs, the catalogue version is published, each Member
    State has a published layer on it (the run records that exact layer version), and each
    document is the organisation's, ready, and wholly embedded in the current space, which the
    run keeps. The parameters are the defaults of `RunParameters`."""
    require_capability(actor, organisation, Capability.RUN_ASSESSMENT)
    catalogue_version = inputs.catalogue_version
    _require_published(catalogue_version)
    layers = _layers_of(catalogue_version, inputs.member_states)
    space = current_space()
    if space is None:
        raise NoEmbeddingModelError
    chosen = _documents_to_read(organisation, [document.pk for document in inputs.documents], space)
    with transaction.atomic():
        run = AssessmentRun.objects.create(
            organisation=organisation,
            name=inputs.name,
            catalogue_version=catalogue_version,
            document_count=len(chosen),
            space=space,
            parameters=RunParameters().as_json(),
            started_by=actor,
        )
        run.national_layers.set(layers)
        RunDocument.objects.bulk_create(
            RunDocument(organisation=organisation, run=run, document=document)
            for document in chosen
        )
        audit.record(
            actor,
            actions.ASSESSMENT_RUN_CREATED,
            run,
            {
                "catalogue_version_id": catalogue_version.pk,
                "national_layer_ids": [layer.pk for layer in layers],
                "document_ids": [document.pk for document in chosen],
                "space_id": space.pk,
            },
            organisation,
        )
        queue_assessment(run)
    return run


def _require_published(catalogue_version: CatalogueVersion) -> None:
    # Read again: the caller's copy may predate a withdrawal.
    state = CatalogueVersion.objects.values_list("state", flat=True).get(pk=catalogue_version.pk)
    if state != VersionState.PUBLISHED:
        raise CatalogueVersionNotPublishedError(str(catalogue_version))


def _layers_of(
    catalogue_version: CatalogueVersion, member_states: Iterable[str]
) -> list[NationalLayerVersion]:
    """The one published layer of each Member State on the version."""
    wanted = sorted(set(member_states))
    layers = {
        layer.member_state: layer
        for layer in published_layers(catalogue_version).filter(member_state__in=wanted)
    }
    for member_state in wanted:
        if member_state not in layers:
            raise NoPublishedLayerError(member_state, str(catalogue_version))
    return [layers[member_state] for member_state in wanted]


def _documents_to_read(
    organisation: Organisation, document_ids: Sequence[int], space: EmbeddingSpace
) -> list[Document]:
    """The documents, read again within the organisation, in id order; another organisation's
    document is refused as one that does not exist (docs/ARCHITECTURE.md section 5)."""
    if not document_ids:
        raise NoDocumentsError
    found = {
        document.pk: document
        for document in documents_of_organisation(organisation).filter(pk__in=document_ids)
    }
    for document_id in sorted(set(document_ids)):
        document = found.get(document_id)
        if document is None:
            raise DocumentNotFoundError(document_id, organisation.pk)
        if not fully_embedded(document, space):
            raise DocumentNotEmbeddedError(document.title)
    return [found[document_id] for document_id in sorted(found)]
