"""Creating a gold set, labelling it and freezing it, through the services and the database."""

from collections.abc import Callable

import pytest
from django.db import DatabaseError, connection, transaction

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.models import User
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.services.withdraw import withdraw
from kanon.documents.models import PassageGeneration
from kanon.documents.services.delete import delete
from kanon.evaluation.errors import (
    CatalogueVersionNotPublishedError,
    DocumentNotReadyError,
    GoldSetFrozenError,
    GoldSetIncompleteError,
    NoDocumentsError,
    NotEvaluationOrganisationError,
    NotInGoldSetError,
)
from kanon.evaluation.models import GoldLabel, GoldReading, GoldSet, GoldSetDocument, GoldSetState
from kanon.evaluation.selectors import (
    Pair,
    gold_documents,
    has_read,
    labels_on,
    left_to_read,
    next_unread,
    pairs_of,
    passages_to_label,
)
from kanon.evaluation.services.create import create_gold_set
from kanon.evaluation.services.label import freeze, save_labels
from tests.concurrency import run_held_up
from tests.factories import (
    import_published_catalogue,
    label_pair,
    make_gold_set,
    make_member,
    make_organisation,
    make_passage,
    make_ready_document,
    make_validator,
    read_every_pair,
)

TEXTS = ["Backups are tested.", "Visitors sign in.", "Systems have an owner."]


def frozen_gold_set() -> tuple[GoldSet, User]:
    """A frozen gold set of one document, one passage of which its owner marked for the first
    requirement."""
    gold_set, owner = make_gold_set([TEXTS])
    read_every_pair(gold_set, owner)
    label_pair(gold_set, pairs_of(gold_set)[0], owner, [2])
    freeze(gold_set, owner)
    gold_set.refresh_from_db()
    return gold_set, owner


def marked_ordinals(gold_set: GoldSet, pair: Pair, labeller: User) -> list[int]:
    marked = passages_to_label(pair.document).filter(pk__in=labels_on(gold_set, pair, labeller))
    return list(marked.values_list("ordinal", flat=True))


# Creating


@pytest.mark.django_db
def test_a_gold_set_is_refused_outside_an_evaluation_organisation() -> None:
    version = import_published_catalogue().catalogue_version
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    document = make_ready_document(organisation, owner, TEXTS)

    with pytest.raises(NotEvaluationOrganisationError):
        create_gold_set(organisation, owner, "Set", version, [document])


@pytest.mark.django_db
def test_labelling_and_freezing_stop_when_the_organisation_is_no_longer_for_evaluation() -> None:
    gold_set, owner = make_gold_set([TEXTS])
    (pair, *_) = pairs_of(gold_set)
    gold_set.organisation.is_evaluation = False
    gold_set.organisation.save()

    with pytest.raises(NotEvaluationOrganisationError):
        save_labels(gold_set, pair, owner, [], read=True)
    with pytest.raises(NotEvaluationOrganisationError):
        freeze(gold_set, owner)


@pytest.mark.django_db
def test_a_viewer_may_neither_create_nor_label_nor_freeze() -> None:
    gold_set, _ = make_gold_set([TEXTS])
    viewer = make_member(gold_set.organisation, Role.VIEWER)
    (pair, *_) = pairs_of(gold_set)

    with pytest.raises(CapabilityRequiredError):
        create_gold_set(
            gold_set.organisation,
            viewer,
            "Set",
            gold_set.catalogue_version,
            [pair.document.document],
        )
    with pytest.raises(CapabilityRequiredError):
        save_labels(gold_set, pair, viewer, [], read=True)
    with pytest.raises(CapabilityRequiredError):
        freeze(gold_set, viewer)


@pytest.mark.django_db
def test_another_organisations_document_is_refused() -> None:
    gold_set, owner = make_gold_set([TEXTS])
    other, _ = make_gold_set([TEXTS])
    (foreign,) = gold_documents(other)

    with pytest.raises(DocumentNotReadyError):
        create_gold_set(
            gold_set.organisation, owner, "Set", gold_set.catalogue_version, [foreign.document]
        )


@pytest.mark.django_db
def test_a_gold_set_needs_a_document_and_a_published_catalogue_version() -> None:
    gold_set, owner = make_gold_set([TEXTS])
    (document,) = gold_documents(gold_set)
    version = gold_set.catalogue_version

    with pytest.raises(NoDocumentsError):
        create_gold_set(gold_set.organisation, owner, "Set", version, [])
    withdraw(version, make_validator())
    with pytest.raises(CatalogueVersionNotPublishedError):
        create_gold_set(gold_set.organisation, owner, "Set", version, [document.document])


@pytest.mark.django_db
def test_a_gold_set_keeps_the_passages_its_labellers_read_when_a_document_is_read_again() -> None:
    gold_set, _ = make_gold_set([TEXTS])
    (gold_document,) = gold_documents(gold_set)
    later = PassageGeneration("later", "later")
    make_passage(gold_document.document, 0, "Cut in another way.", generation=later)
    gold_document.document.mark_ready(later)

    (after,) = gold_documents(gold_set)

    assert [passage.text for passage in passages_to_label(after)] == TEXTS


# Labelling


@pytest.mark.django_db
def test_saving_replaces_the_labellers_own_labels_and_leaves_the_others() -> None:
    gold_set, first = make_gold_set([TEXTS])
    second = make_member(gold_set.organisation, Role.REVIEWER)
    pair, other_requirement = pairs_of(gold_set)
    label_pair(gold_set, pair, second, [0, 1])
    label_pair(gold_set, other_requirement, first, [0])
    label_pair(gold_set, pair, first, [0, 2])

    label_pair(gold_set, pair, first, [1, 2])

    assert marked_ordinals(gold_set, pair, first) == [1, 2]
    assert marked_ordinals(gold_set, pair, second) == [0, 1]
    assert marked_ordinals(gold_set, other_requirement, first) == [0]


@pytest.mark.django_db
def test_read_with_nothing_found_differs_from_not_read() -> None:
    gold_set, owner = make_gold_set([TEXTS])
    pair, other = pairs_of(gold_set)

    label_pair(gold_set, pair, owner)
    label_pair(gold_set, other, owner, [0], read=False)

    assert has_read(gold_set, pair, owner)
    assert not has_read(gold_set, other, owner)
    label_pair(gold_set, pair, owner, read=False)
    assert not has_read(gold_set, pair, owner)


@pytest.mark.django_db
def test_every_save_is_an_audit_event() -> None:
    gold_set, owner = make_gold_set([TEXTS])
    pair = pairs_of(gold_set)[0]

    label_pair(gold_set, pair, owner, [1])

    event = AuditEvent.objects.get(action=actions.GOLD_SET_LABELLED)
    assert event.actor == owner
    assert event.data == {
        "requirement_id": pair.requirement.pk,
        "document_id": pair.document.document_id,
        "passage_ids": sorted(labels_on(gold_set, pair, owner)),
        "read": True,
    }


@pytest.mark.django_db
def test_a_passage_or_a_document_of_another_gold_set_is_refused() -> None:
    gold_set, owner = make_gold_set([TEXTS])
    other, _ = make_gold_set([TEXTS])
    pair, foreign = pairs_of(gold_set)[0], pairs_of(other)[0]
    foreign_passages = [passage.pk for passage in passages_to_label(foreign.document)]

    with pytest.raises(NotInGoldSetError):
        save_labels(gold_set, pair, owner, foreign_passages, read=True)
    with pytest.raises(NotInGoldSetError):
        save_labels(gold_set, foreign, owner, [], read=True)

    assert not GoldLabel.objects.for_organisation(gold_set.organisation).exists()


@pytest.mark.django_db
def test_the_next_unread_pair_follows_the_last_one_and_starts_again_at_the_end() -> None:
    gold_set, owner = make_gold_set([TEXTS, TEXTS])
    first, second, third, fourth = pairs_of(gold_set)
    label_pair(gold_set, second, owner)
    label_pair(gold_set, fourth, owner)

    assert next_unread(gold_set, owner) == first
    assert next_unread(gold_set, owner, after=first) == third
    assert next_unread(gold_set, owner, after=fourth) == first


# Freezing


@pytest.mark.django_db
def test_freezing_needs_one_person_who_has_read_every_pair_and_names_the_missing() -> None:
    """Two people who read half each do not make up for each other."""
    gold_set, first = make_gold_set([TEXTS, TEXTS])
    second = make_member(gold_set.organisation, Role.REVIEWER)
    pairs = pairs_of(gold_set)
    for pair in pairs[:3]:
        label_pair(gold_set, pair, first)
    label_pair(gold_set, pairs[3], second)

    with pytest.raises(GoldSetIncompleteError) as refusal:
        freeze(gold_set, first)

    assert left_to_read(gold_set) == [pairs[3]]
    assert str(pairs[3]) in str(refusal.value)
    assert str(pairs[0]) not in str(refusal.value)
    label_pair(gold_set, pairs[3], first)
    freeze(gold_set, second)
    gold_set.refresh_from_db()
    assert gold_set.is_frozen
    assert AuditEvent.objects.filter(action=actions.GOLD_SET_FROZEN, actor=second).count() == 1


@pytest.mark.django_db
def test_an_unread_gold_set_misses_every_pair() -> None:
    gold_set, _ = make_gold_set([TEXTS])

    assert left_to_read(gold_set) == pairs_of(gold_set)


@pytest.mark.django_db
def test_a_gold_set_whose_documents_are_all_deleted_cannot_be_frozen() -> None:
    gold_set, owner = make_gold_set([TEXTS])
    (document,) = gold_documents(gold_set)
    delete(document.document, owner)

    with pytest.raises(GoldSetIncompleteError, match="no document left"):
        freeze(gold_set, owner)


@pytest.mark.django_db
def test_a_frozen_gold_set_takes_no_label_and_no_second_freeze() -> None:
    gold_set, owner = frozen_gold_set()

    with pytest.raises(GoldSetFrozenError):
        label_pair(gold_set, pairs_of(gold_set)[0], owner, [0])
    with pytest.raises(GoldSetFrozenError):
        freeze(gold_set, owner)


def _add_label(gold_set: GoldSet) -> None:
    pair = pairs_of(gold_set)[1]
    GoldLabel.objects.create(
        organisation=gold_set.organisation,
        gold_set=gold_set,
        requirement=pair.requirement,
        passage=passages_to_label(pair.document)[0],
        labeller=GoldLabel.objects.for_organisation(gold_set.organisation)[0].labeller,
    )


def _add_reading(gold_set: GoldSet) -> None:
    pair = pairs_of(gold_set)[0]
    GoldReading.objects.create(
        organisation=gold_set.organisation,
        gold_set=gold_set,
        requirement=pair.requirement,
        document=pair.document.document,
        labeller=make_member(gold_set.organisation, Role.REVIEWER),
    )


def _add_document(gold_set: GoldSet) -> None:
    owner = make_member(gold_set.organisation, Role.OWNER)
    GoldSetDocument.objects.create(
        organisation=gold_set.organisation,
        gold_set=gold_set,
        document=make_ready_document(gold_set.organisation, owner, TEXTS),
        chunker_version="2",
        parser_version="1",
    )


CHANGES: dict[str, Callable[[GoldSet], object]] = {
    "add a label": _add_label,
    "add a mark": _add_reading,
    "add a document": _add_document,
    "remove the labels": lambda gold_set: GoldLabel.objects.for_organisation(
        gold_set.organisation
    ).delete(),
    "remove the marks": lambda gold_set: GoldReading.objects.for_organisation(
        gold_set.organisation
    ).delete(),
    "remove the documents": lambda gold_set: GoldSetDocument.objects.for_organisation(
        gold_set.organisation
    ).delete(),
    "change a label": lambda gold_set: GoldLabel.objects.for_organisation(
        gold_set.organisation
    ).update(requirement=pairs_of(gold_set)[1].requirement),
    "open it again": lambda gold_set: GoldSet.objects.for_organisation(
        gold_set.organisation
    ).update(state=GoldSetState.OPEN),
    "delete it": lambda gold_set: GoldSet.objects.for_organisation(gold_set.organisation).delete(),
}


@pytest.mark.django_db
@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES.keys())
def test_the_database_refuses_every_change_to_a_frozen_gold_set(
    change: Callable[[GoldSet], object],
) -> None:
    gold_set, _ = frozen_gold_set()

    with pytest.raises(DatabaseError, match="gold set"), transaction.atomic():
        change(gold_set)
        with connection.cursor() as cursor:
            # The refusal of a removal waits for the commit, which this test never reaches.
            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")


@pytest.mark.django_db
def test_an_open_gold_set_can_be_deleted_with_its_rows() -> None:
    gold_set, owner = make_gold_set([TEXTS])
    label_pair(gold_set, pairs_of(gold_set)[0], owner, [0])

    gold_set.delete()
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")

    assert not GoldLabel.objects.for_organisation(owner.memberships.get().organisation).exists()


@pytest.mark.usefixtures("committed_db")
def test_a_deleted_document_takes_its_labels_from_a_frozen_gold_set_too() -> None:
    gold_set, owner = frozen_gold_set()
    (document,) = gold_documents(gold_set)

    delete(document.document, owner)

    for model in (GoldLabel, GoldReading, GoldSetDocument):
        assert not model._default_manager.for_organisation(gold_set.organisation).exists()
    gold_set.refresh_from_db()
    assert gold_set.is_frozen
    assert gold_set.document_count == 1


@pytest.mark.usefixtures("committed_db")
def test_a_label_inserted_beside_a_freeze_waits_for_it_and_is_refused() -> None:
    gold_set, owner = make_gold_set([TEXTS])
    read_every_pair(gold_set, owner)
    label_pair(gold_set, pairs_of(gold_set)[0], owner, [0])

    with pytest.raises(DatabaseError, match="frozen"):
        run_held_up(lambda: freeze(gold_set, owner), lambda: _add_label(gold_set))
