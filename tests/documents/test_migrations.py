"""Migration 0004 (passage generations): existing passages are backfilled into their document's
generation, and undoing it keeps each document's current generation only."""

from typing import Any

import pytest

from kanon.accounts.models import Organisation
from kanon.accounts.permissions import Role
from kanon.documents.models import Document, DocumentState, Passage, PassageGeneration
from tests.factories import make_member, make_organisation
from tests.migrations import migrate

BEFORE = ("documents", "0003_passage_same_organisation_as_document")
AFTER = ("documents", "0004_passage_generations")


@pytest.fixture
def at_0003(latest_migrations_after: None) -> Any:  # noqa: ARG001 -- requested for its setup
    """The documents app migrated back to 0003, as its historical apps."""
    return migrate(BEFORE)


def old_document(apps: Any, organisation: Organisation, serial: int, **fields: object) -> Any:
    owner = make_member(organisation, Role.OWNER)
    return apps.get_model("documents", "Document").objects.create(
        organisation_id=organisation.pk,
        title="Policy",
        original_filename="policy.md",
        media_type="text/markdown",
        size_bytes=1,
        sha256=f"{serial:064x}",
        storage_name=f"{serial:032x}",
        uploaded_by_id=owner.pk,
        **fields,
    )


def old_passage(apps: Any, document: Any, ordinal: int) -> None:
    apps.get_model("documents", "Passage").objects.create(
        organisation_id=document.organisation_id,
        document_id=document.pk,
        ordinal=ordinal,
        text="Backups are tested.",
        char_start=0,
        char_end=19,
        text_hash="0" * 64,
    )


def test_existing_passages_join_their_documents_generation(at_0003: Any) -> None:
    organisation = make_organisation()
    read = old_document(at_0003, organisation, 1, state="ready", chunker_version="1")
    old_passage(at_0003, read, 1)
    old_passage(at_0003, read, 2)
    failed = old_document(at_0003, organisation, 2, state="failed", failure_reason="No text.")

    migrate(AFTER)

    documents = Document.objects.for_organisation(organisation)
    assert documents.get(pk=read.pk).generation == PassageGeneration("1", "1")
    assert documents.get(pk=failed.pk).generation is None
    passages = Passage.objects.for_organisation(organisation).order_by("ordinal")
    assert [(p.chunker_version, p.parser_version, p.ordinal) for p in passages] == [
        ("1", "1", 1),
        ("1", "1", 2),
    ]


def test_undoing_it_keeps_only_each_documents_current_generation(at_0003: Any) -> None:
    organisation = make_organisation()
    document = old_document(at_0003, organisation, 3, state="ready", chunker_version="1")
    old_passage(at_0003, document, 1)
    migrate(AFTER)
    current = Passage.objects.for_organisation(organisation).get()
    Passage.objects.create(
        organisation=organisation,
        document_id=document.pk,
        chunker_version="0",
        parser_version="1",
        ordinal=1,
        text="An earlier generation.",
        char_start=0,
        char_end=22,
        text_hash="1" * 64,
    )
    Document.objects.for_organisation(organisation).filter(pk=document.pk).update(
        failure_reason="A later reading failed."
    )

    apps = migrate(BEFORE)

    passages = apps.get_model("documents", "Passage").objects.filter(document_id=document.pk)
    assert list(passages.values_list("pk", flat=True)) == [current.pk]
    old = apps.get_model("documents", "Document").objects.get(pk=document.pk)
    assert (old.state, old.failure_reason) == (DocumentState.READY, "")
