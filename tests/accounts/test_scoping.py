from collections.abc import Callable
from typing import Any

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models import Count, Prefetch, QuerySet

from kanon.accounts.errors import (
    MissingOrganisationError,
    OrganisationChangeError,
    UnscopedQueryError,
)
from kanon.accounts.models import Organisation
from kanon.accounts.scoping import OrganisationScopedQuerySet
from tests.accounts.scoped_model import (
    ScopedNote,
    ScopedReply,
    reverse_reply_note_constraint,
    scoped_note_table,
)
from tests.factories import make_organisation

UNSCOPED_QUERIES: dict[str, Callable[[], Any]] = {
    "all": lambda: list(ScopedNote.objects.all()),
    "filter": lambda: list(ScopedNote.objects.filter(text="a")),
    "get": lambda: ScopedNote.objects.get(pk=1),
    "first": ScopedNote.objects.first,
    "count": ScopedNote.objects.count,
    "exists": ScopedNote.objects.exists,
    "aggregate": lambda: ScopedNote.objects.aggregate(total=Count("id")),
    "values_list": lambda: list(ScopedNote.objects.values_list("text", flat=True)),
    "iterator": lambda: list(ScopedNote.objects.iterator()),
    "update": lambda: ScopedNote.objects.update(text="b"),
    "delete": lambda: ScopedNote.objects.all().delete(),
    "subquery": lambda: list(
        ScopedNote.all_organisations.filter(pk__in=ScopedNote.objects.values("pk"))
    ),
    "raw": lambda: list(ScopedNote.objects.raw("SELECT * FROM scoping_tests_scopednote")),
}


@pytest.mark.django_db
@pytest.mark.parametrize("query", UNSCOPED_QUERIES.values(), ids=UNSCOPED_QUERIES.keys())
def test_unscoped_query_on_a_scoped_model_raises(query: Callable[[], Any]) -> None:
    with scoped_note_table(), pytest.raises(UnscopedQueryError, match="for_organisation"):
        query()


@pytest.mark.django_db
def test_for_organisation_returns_only_that_organisations_rows() -> None:
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        ScopedNote.objects.create(organisation=first, text="first")
        ScopedNote.objects.create(organisation=second, text="second")

        texts = list(ScopedNote.objects.for_organisation(first).values_list("text", flat=True))
        count = ScopedNote.objects.for_organisation(second).count()

    assert texts == ["first"]
    assert count == 1


@pytest.mark.django_db
def test_for_organisation_id_finds_only_that_organisations_rows_and_none_for_an_unknown_id() -> (
    None
):
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        note = ScopedNote.objects.create(organisation=first, text="first")
        ScopedNote.objects.create(organisation=second, text="second")

        own = ScopedNote.objects.for_organisation_id(first.pk).filter(pk=note.pk).first()
        others = ScopedNote.objects.for_organisation_id(second.pk).filter(pk=note.pk).first()
        unknown = ScopedNote.objects.for_organisation_id(second.pk + 1000).count()

    assert own == note
    assert others is None
    assert unknown == 0


@pytest.mark.django_db
def test_chained_queries_after_for_organisation_stay_scoped_and_run() -> None:
    organisation = make_organisation()
    with scoped_note_table():
        note = ScopedNote.objects.create(organisation=organisation, text="a")

        scoped = ScopedNote.objects.for_organisation(organisation)
        updated = scoped.filter(text="a").update(text="b")
        fetched = scoped.get(pk=note.pk)

    assert updated == 1
    assert fetched.text == "b"


@pytest.mark.django_db
def test_all_organisations_reads_every_organisations_rows() -> None:
    with scoped_note_table():
        ScopedNote.objects.create(organisation=make_organisation(), text="first")
        ScopedNote.objects.create(organisation=make_organisation(), text="second")

        count = ScopedNote.all_organisations.count()

    assert count == 2


def test_saving_without_an_organisation_is_refused() -> None:
    with pytest.raises(MissingOrganisationError):
        ScopedNote(text="orphan").save()


@pytest.mark.django_db
def test_delete_after_for_organisation_removes_only_that_organisations_rows() -> None:
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        ScopedNote.objects.create(organisation=first, text="first")
        ScopedNote.objects.create(organisation=second, text="second")

        ScopedNote.objects.for_organisation(first).delete()
        remaining = list(ScopedNote.all_organisations.values_list("text", flat=True))

    assert remaining == ["second"]


def scoped(organisation: Organisation) -> OrganisationScopedQuerySet[ScopedNote]:
    return ScopedNote.objects.for_organisation(organisation)


# Each combines a query scoped to the first organisation with one that is not scoped to it.
MIXED_COMBINATIONS: dict[str, Callable[[Organisation, Organisation], QuerySet[ScopedNote]]] = {
    "scoped | unscoped": lambda first, _: scoped(first) | ScopedNote.objects.filter(text="b"),
    "scoped ^ unscoped": lambda first, _: scoped(first) ^ ScopedNote.objects.filter(text="b"),
    "scoped & unscoped": lambda first, _: scoped(first) & ScopedNote.objects.filter(text="b"),
    "scoped(A) | scoped(B)": lambda first, second: scoped(first) | scoped(second),
    "scoped(A)[:1] | scoped(B)": lambda first, second: scoped(first)[:1] | scoped(second),
    "scoped | all_organisations": lambda first, _: (
        scoped(first) | ScopedNote.all_organisations.filter(text="b")
    ),
    "scoped(A).union(scoped(B))": lambda first, second: scoped(first).union(scoped(second)),
    "scoped(A).union(unscoped)": lambda first, _: scoped(first).union(ScopedNote.objects.all()),
}


@pytest.mark.django_db
@pytest.mark.parametrize("combine", MIXED_COMBINATIONS.values(), ids=MIXED_COMBINATIONS.keys())
def test_combining_queries_of_different_organisations_raises(
    combine: Callable[[Organisation, Organisation], QuerySet[ScopedNote]],
) -> None:
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        ScopedNote.objects.create(organisation=first, text="a")
        ScopedNote.objects.create(organisation=second, text="b")

        with pytest.raises(UnscopedQueryError):
            list(combine(first, second))


@pytest.mark.django_db
def test_combining_queries_of_the_same_organisation_runs() -> None:
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        ScopedNote.objects.create(organisation=first, text="a")
        ScopedNote.objects.create(organisation=first, text="b")
        ScopedNote.objects.create(organisation=second, text="b")

        either = scoped(first).filter(text="a") | scoped(first).filter(text="b")
        union = scoped(first).filter(text="a").union(scoped(first).filter(text="b"))
        texts = sorted(note.text for note in either)
        union_texts = sorted(note.text for note in union)

    assert texts == ["a", "b"]
    assert union_texts == ["a", "b"]


@pytest.mark.django_db
def test_raw_sql_is_refused_even_after_for_organisation() -> None:
    organisation = make_organisation()
    with scoped_note_table(), pytest.raises(UnscopedQueryError):
        list(scoped(organisation).raw("SELECT * FROM scoping_tests_scopednote"))


@pytest.mark.django_db
def test_a_reverse_manager_needs_for_organisation_even_from_a_scoped_parent() -> None:
    organisation = make_organisation()
    with scoped_note_table():
        note = ScopedNote.objects.create(organisation=organisation, text="a")
        ScopedReply.objects.create(organisation=organisation, note=note, text="reply")
        parent = scoped(organisation).get(pk=note.pk)

        with pytest.raises(UnscopedQueryError):
            list(parent.replies.all())
        replies = list(parent.replies.for_organisation(organisation).values_list("text", flat=True))

    assert replies == ["reply"]


@pytest.mark.django_db
def test_prefetch_related_needs_a_scoped_prefetch_queryset() -> None:
    organisation = make_organisation()
    with scoped_note_table():
        note = ScopedNote.objects.create(organisation=organisation, text="a")
        ScopedReply.objects.create(organisation=organisation, note=note, text="reply")

        with pytest.raises(UnscopedQueryError):
            list(scoped(organisation).prefetch_related("replies"))
        scoped_replies = Prefetch(
            "replies", queryset=ScopedReply.objects.for_organisation(organisation)
        )
        (fetched,) = scoped(organisation).prefetch_related(scoped_replies)
        replies = [reply.text for reply in fetched.replies.all()]

    assert replies == ["reply"]


def committed(write: Callable[[], object]) -> None:
    """Run `write` and check the deferred constraints as a commit would, in a savepoint that
    a refusal rolls back."""
    with transaction.atomic():
        write()
        connection.check_constraints()


@pytest.mark.django_db
def test_a_reply_to_a_note_of_its_own_organisation_is_accepted() -> None:
    organisation = make_organisation()
    with scoped_note_table():
        note = ScopedNote.objects.create(organisation=organisation, text="a")

        committed(lambda: ScopedReply.objects.create(organisation=organisation, note=note))

        count = ScopedReply.objects.for_organisation(organisation).count()

    assert count == 1


# Each writes, in organisation A, a reply that points at organisation B's note.
CROSS_ORGANISATION_WRITES: dict[str, Callable[[Organisation, ScopedNote, ScopedNote], object]] = {
    "create": lambda first, _, other: ScopedReply.objects.create(organisation=first, note=other),
    "bulk_create": lambda first, _, other: ScopedReply.objects.bulk_create(
        [ScopedReply(organisation=first, note=other)]
    ),
    "scoped update": lambda first, own, other: (
        ScopedReply.objects.create(organisation=first, note=own),
        scoped_replies(first).update(note=other),
    ),
}


def scoped_replies(organisation: Organisation) -> OrganisationScopedQuerySet[ScopedReply]:
    return ScopedReply.objects.for_organisation(organisation)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "write", CROSS_ORGANISATION_WRITES.values(), ids=CROSS_ORGANISATION_WRITES.keys()
)
def test_a_reply_pointing_at_another_organisations_note_is_refused_by_the_database(
    write: Callable[[Organisation, ScopedNote, ScopedNote], object],
) -> None:
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        own = ScopedNote.objects.create(organisation=first, text="A's note")
        other = ScopedNote.objects.create(organisation=second, text="B's secret")

        with pytest.raises(IntegrityError, match="same_organisation"):
            committed(lambda: write(first, own, other))


@pytest.mark.django_db
def test_moving_a_note_that_has_replies_to_another_organisation_is_refused_by_the_database() -> (
    None
):
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        note = ScopedNote.objects.create(organisation=first, text="a")
        ScopedReply.objects.create(organisation=first, note=note)
        note.organisation = second

        with pytest.raises(IntegrityError, match="same_organisation"):
            committed(note.save)


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["organisation", "organisation_id"])
def test_a_scoped_update_that_sets_the_organisation_raises(field: str) -> None:
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        ScopedNote.objects.create(organisation=first, text="a")

        with pytest.raises(OrganisationChangeError):
            scoped(first).update(**{field: second if field == "organisation" else second.pk})
        remaining = scoped(first).count()

    assert remaining == 1


@pytest.mark.django_db
def test_a_scoped_bulk_update_of_the_organisation_raises() -> None:
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        note = ScopedNote.objects.create(organisation=first, text="a")
        note.organisation = second

        with pytest.raises(OrganisationChangeError):
            scoped(first).bulk_update([note], ["organisation"])


@pytest.mark.django_db
def test_the_same_organisation_constraint_reverses() -> None:
    first, second = make_organisation(), make_organisation()
    with scoped_note_table():
        reverse_reply_note_constraint()
        other = ScopedNote.objects.create(organisation=second, text="B's note")

        committed(lambda: ScopedReply.objects.create(organisation=first, note=other))

        count = ScopedReply.objects.for_organisation(first).count()

    assert count == 1
