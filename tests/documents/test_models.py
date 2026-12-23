"""Invariants the database keeps for documents and passages, whatever code writes them."""

import pytest
from django.db import IntegrityError, connection, transaction

from kanon.accounts.permissions import Role
from kanon.documents.chunking import chunk
from kanon.documents.models import Document, Passage
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from tests.factories import make_document, make_member, make_organisation, make_passage


@pytest.mark.django_db
def test_a_passage_pointing_at_another_organisations_document_is_refused_by_the_database() -> None:
    first, second = make_organisation(), make_organisation()
    theirs = make_document(second, make_member(second, Role.OWNER))

    with pytest.raises(IntegrityError, match="same_organisation"), transaction.atomic():
        Passage.objects.create(
            organisation=first,
            document=theirs,
            chunker_version="2",
            parser_version="1",
            ordinal=0,
            text="Backups are tested.",
            char_start=0,
            char_end=19,
            text_hash="0" * 64,
        )
        connection.check_constraints()


@pytest.mark.django_db
def test_a_factory_passage_hashes_its_text_as_the_chunker_does() -> None:
    organisation = make_organisation()
    document = make_document(organisation, make_member(organisation, Role.OWNER))
    text = "Back\u00adups  run nightly.\n"

    passage = make_passage(document, text=text)

    (draft,) = chunk([ParsedBlock(text, None, (), BlockKind.PARAGRAPH)])
    assert passage.text_hash == draft.text_hash


def passage_in(document: Document, chunker_version: str, parser_version: str) -> Passage:
    return Passage.objects.create(
        organisation_id=document.organisation_id,
        document=document,
        chunker_version=chunker_version,
        parser_version=parser_version,
        ordinal=1,
        text="Backups are tested.",
        char_start=0,
        char_end=19,
        text_hash="0" * 64,
    )


@pytest.mark.django_db
def test_two_generations_of_a_document_each_have_their_own_ordinals() -> None:
    organisation = make_organisation()
    document = make_document(organisation, make_member(organisation, Role.OWNER))
    passage_in(document, "2", "1")
    passage_in(document, "3", "1")
    passage_in(document, "2", "2")

    with pytest.raises(IntegrityError, match="unique_ordinal_in_generation"), transaction.atomic():
        passage_in(document, "2", "1")


@pytest.mark.django_db
def test_a_passage_without_a_generation_is_refused_by_the_database() -> None:
    organisation = make_organisation()
    document = make_document(organisation, make_member(organisation, Role.OWNER))

    with pytest.raises(IntegrityError, match="passage_has_generation"), transaction.atomic():
        passage_in(document, "", "1")
    with pytest.raises(IntegrityError, match="passage_has_generation"), transaction.atomic():
        passage_in(document, "2", "")
