"""Retrieval: the queries of a requirement, the passages nearest to each within one
organisation, and one ranked list with what drove each passage."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role
from kanon.ai.testing import HashEmbedder, use_fake_models
from kanon.catalogue.models import EvidenceExample, NationalProvision, RecordType, Requirement
from kanon.documents.models import Document
from kanon.matching.models import EmbeddingSpace
from kanon.matching.retrieval import Hit, Query, merge, nearest, queries_for
from kanon.matching.services.embed import embed_document
from kanon.matching.spaces import current_space
from kanon_catalogue.schema import Relation
from tests.factories import (
    import_catalogue,
    make_member,
    make_organisation,
    make_ready_document,
)

POLICY = "Backups are tested every month and restored once a year."


def space() -> EmbeddingSpace:
    current = current_space()
    assert current is not None
    return current


def embedded_document(organisation: Organisation, owner: User, texts: list[str]) -> Document:
    document = make_ready_document(organisation, owner, texts)
    embed_document(document.pk, organisation.pk, space().pk)
    return document


def member_organisation() -> tuple[Organisation, User]:
    organisation = make_organisation()
    return organisation, make_member(organisation, Role.OWNER)


def query_vector(text: str) -> list[float]:
    return HashEmbedder().embed([text])[0]


@pytest.mark.django_db
def test_the_queries_of_a_requirement_are_its_text_examples_and_provisions_with_text() -> None:
    result = import_catalogue()
    requirements = Requirement.objects.filter(catalogue_version=result.catalogue_version)
    examples = list(EvidenceExample.objects.filter(requirement__in=requirements))
    provisions = list(NationalProvision.objects.filter(requirement__in=requirements))
    inventory, reporting = requirements.order_by("position")

    assert queries_for(inventory, examples, provisions) == [
        Query(RecordType.REQUIREMENT, inventory.pk),
        Query(RecordType.EVIDENCE_EXAMPLE, examples[0].pk),
        Query(RecordType.NATIONAL_PROVISION, provisions[0].pk),
    ]
    none_found = NationalProvision.objects.get(relation=Relation.NONE_FOUND)
    assert none_found.requirement == reporting
    assert queries_for(reporting, examples, provisions) == [
        Query(RecordType.REQUIREMENT, reporting.pk)
    ]


@pytest.mark.django_db
def test_nearest_orders_by_cosine_similarity_within_the_chosen_documents() -> None:
    with use_fake_models():
        organisation, owner = member_organisation()
        document = embedded_document(
            organisation, owner, ["Visitors sign in at the desk.", POLICY, "Backups are kept."]
        )
        other = embedded_document(organisation, owner, [POLICY])

        hits = nearest(space(), organisation, [document.pk], query_vector(POLICY), 2)

    passages = list(document.passages.for_organisation(organisation).order_by("ordinal"))
    assert [hit.passage_id for hit in hits] == [passages[1].pk, passages[2].pk]
    assert hits[0].similarity == pytest.approx(1.0, abs=1e-6)
    other_passage = other.passages.for_organisation(organisation).get()
    assert other_passage.pk not in {hit.passage_id for hit in hits}


@pytest.mark.django_db
def test_another_organisations_passages_are_never_found_even_when_identical() -> None:
    with use_fake_models():
        organisation, owner = member_organisation()
        own = embedded_document(organisation, owner, [POLICY])
        other_organisation, other_owner = member_organisation()
        theirs = embedded_document(other_organisation, other_owner, [POLICY, POLICY])

        hits = nearest(space(), organisation, [own.pk, theirs.pk], query_vector(POLICY), 10)

    own_passage = own.passages.for_organisation(organisation).get()
    assert [hit.passage_id for hit in hits] == [own_passage.pk]


@pytest.mark.django_db
def test_the_retrieval_sql_filters_by_organisation_before_ordering() -> None:
    with use_fake_models():
        organisation, owner = member_organisation()
        document = embedded_document(organisation, owner, [POLICY])
        target = space()

        with CaptureQueriesContext(connection) as captured:
            nearest(target, organisation, [document.pk], query_vector(POLICY), 5)

    (query,) = captured.captured_queries
    sql = query["sql"]
    where, order = sql.index(" WHERE "), sql.index(" ORDER BY ")
    organisation_filter = sql.index(
        f'"matching_passageembedding"."organisation_id" = {organisation.pk}'
    )
    assert where < organisation_filter < order
    assert sql.index('"matching_passageembedding"."space_id" =') < order
    # The selected columns are the passage id and its distance; the scan orders by the
    # distance, then by the passage id.
    assert sql.startswith(
        'SELECT "matching_passageembedding"."passage_id" AS "passage_id", '
        '("matching_passageembedding"."vector" <=> '
    )
    assert sql[order:] == " ORDER BY 2 ASC, 1 ASC LIMIT 5"


def test_merge_keeps_the_highest_similarity_and_up_to_three_drivers_per_passage() -> None:
    queries = [
        Query(RecordType.REQUIREMENT, 1),
        *(Query(RecordType.EVIDENCE_EXAMPLE, n) for n in (2, 3, 4)),
    ]
    results = [
        (queries[0], [Hit(10, 0.5), Hit(11, 0.9)]),
        (queries[1], [Hit(10, 0.7)]),
        (queries[2], [Hit(10, 0.6)]),
        (queries[3], [Hit(10, 0.8)]),
    ]

    first, second = merge(results)

    assert (first.passage_id, first.similarity) == (11, 0.9)
    assert (second.passage_id, second.similarity) == (10, 0.8)
    assert [(driver.record_id, driver.similarity) for driver in second.drivers] == [
        (4, 0.8),
        (2, 0.7),
        (3, 0.6),
    ]


def test_equal_similarities_rank_by_passage_id_and_the_earlier_query_drives() -> None:
    requirement, example = Query(RecordType.REQUIREMENT, 1), Query(RecordType.EVIDENCE_EXAMPLE, 2)
    results = [
        (requirement, [Hit(30, 0.5), Hit(12, 0.5)]),
        (example, [Hit(21, 0.5), Hit(12, 0.5)]),
    ]

    ranked = merge(results)

    assert [candidate.passage_id for candidate in ranked] == [12, 21, 30]
    assert [driver.kind for driver in ranked[0].drivers] == [
        RecordType.REQUIREMENT,
        RecordType.EVIDENCE_EXAMPLE,
    ]
