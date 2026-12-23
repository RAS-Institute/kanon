"""Export of a gold set and its import: what goes round, and what an untrusted file meets."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import ProtectedError
from pydantic import ValidationError

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Capability, Role
from kanon.accounts.services import delete_user
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.documents.models import Document
from kanon.documents.selectors import passages_of_document
from kanon.documents.services.delete import delete
from kanon.evaluation import gold_set_file
from kanon.evaluation.errors import (
    GoldSetFileError,
    GoldSetFileTooLargeError,
    GoldSetNotFrozenError,
    NoDocumentLeftError,
    NotEvaluationOrganisationError,
)
from kanon.evaluation.models import GoldSet
from kanon.evaluation.selectors import gold_documents, labels_on, pairs_of, readings_by_labeller
from kanon.evaluation.services.create import create_gold_set
from kanon.evaluation.services.label import freeze
from kanon.evaluation.services.transfer import export_gold_set, import_gold_set
from tests.factories import (
    current_generation,
    label_pair,
    make_document,
    make_gold_set,
    make_member,
    make_passage,
    make_superuser,
    make_user,
    read_every_pair,
)

# The same paragraph twice: only its second occurrence is marked below.
TEXTS = ["Backups are tested.", "Systems have an owner.", "Backups are tested."]
CONTENT = b"# Policy\n\nThe same file, uploaded again.\n"
MISSING = "0" * 64


def uploaded_and_read(organisation: Organisation, uploader: User) -> Document:
    """The same file each time, uploaded and cut into the passages of `TEXTS`."""
    document = make_document(organisation, uploader, content=CONTENT)
    for ordinal, text in enumerate(TEXTS):
        make_passage(document, ordinal, text)
    document.mark_ready(current_generation(document))
    return document


def exported() -> tuple[GoldSet, User, User, dict[str, Any]]:
    """A frozen gold set that two people labelled, both, and its exported file. The second has
    read one of the two pairs."""
    gold_set, first = make_gold_set([TEXTS])
    second = make_member(gold_set.organisation, Role.REVIEWER)
    pair, _ = pairs_of(gold_set)
    read_every_pair(gold_set, first)
    label_pair(gold_set, pair, first, [1, 2])
    label_pair(gold_set, pair, second, [1])
    freeze(gold_set, first)
    gold_set.refresh_from_db()
    return gold_set, first, second, json.loads(export_gold_set(gold_set, first))


def upload_of(content: object) -> SimpleUploadedFile:
    return SimpleUploadedFile("gold-set.json", json.dumps(content).encode())


def refused_with(gold_set: GoldSet, content: object, labellers: list[User]) -> list[str]:
    """The problems the import reports; it stores nothing."""
    organisation = gold_set.organisation
    before = GoldSet.objects.for_organisation(organisation).count()
    with pytest.raises(GoldSetFileError) as refusal:
        import_gold_set(
            organisation,
            labellers[0],
            "Copy",
            upload_of(content),
            [labeller.email for labeller in labellers],
        )
    assert GoldSet.objects.for_organisation(organisation).count() == before
    return refusal.value.problems


@pytest.mark.django_db
def test_export_then_import_gives_back_every_label_and_mark() -> None:
    gold_set, first, second, content = exported()

    copy = import_gold_set(
        gold_set.organisation, first, "Copy", upload_of(content), [first.email, second.email]
    )

    assert (copy.name, copy.is_frozen) == ("Copy", False)
    for pair in pairs_of(gold_set):
        for labeller in (first, second):
            assert labels_on(copy, pair, labeller) == labels_on(gold_set, pair, labeller)
    assert readings_by_labeller(copy) == readings_by_labeller(gold_set)
    freeze(copy, first)
    copy.refresh_from_db()
    assert json.loads(export_gold_set(copy, first)) == content


@pytest.mark.django_db
def test_labels_find_their_passages_after_the_document_was_deleted_and_uploaded_again() -> None:
    base, owner = make_gold_set([TEXTS])
    organisation, version = base.organisation, base.catalogue_version
    document = uploaded_and_read(organisation, owner)
    gold_set = create_gold_set(organisation, owner, "Set", version, [document])
    read_every_pair(gold_set, owner)
    label_pair(gold_set, pairs_of(gold_set)[0], owner, [2])
    freeze(gold_set, owner)
    gold_set.refresh_from_db()
    content = json.loads(export_gold_set(gold_set, owner))
    delete(document, owner)
    again = uploaded_and_read(organisation, owner)

    copy = import_gold_set(organisation, owner, "Copy", upload_of(content), [owner.email])

    pair = pairs_of(copy)[0]
    assert pair.document.document == again
    assert labels_on(copy, pair, owner) == {passages_of_document(again).get(ordinal=2).pk}


@pytest.mark.django_db
def test_the_file_names_no_person() -> None:
    gold_set, first, second, _ = exported()

    content = export_gold_set(gold_set, first).decode()

    for labeller in (first, second):
        assert labeller.email not in content
        assert str(labeller.public_id) not in content


@pytest.mark.django_db
def test_an_import_is_recorded_with_who_imported_and_whom_they_named() -> None:
    gold_set, first, second, content = exported()
    importer = make_member(gold_set.organisation, Role.OWNER)

    copy = import_gold_set(
        gold_set.organisation, importer, "Copy", upload_of(content), [first.email, second.email]
    )

    event = AuditEvent.objects.get(action=actions.GOLD_SET_IMPORTED)
    assert (event.actor, event.target_id) == (importer, str(copy.pk))
    assert event.data == {"labeller_ids": [first.pk, second.pk]}
    copy.refresh_from_db()
    assert (copy.imported_by, gold_set.imported_by) == (importer, None)


@pytest.mark.django_db
def test_the_account_of_an_importer_is_not_deleted_from_under_the_note() -> None:
    gold_set, first, second, content = exported()
    importer = make_member(gold_set.organisation, Role.OWNER)
    import_gold_set(
        gold_set.organisation, importer, "Copy", upload_of(content), [first.email, second.email]
    )

    with pytest.raises(ProtectedError):
        delete_user(make_superuser(), importer)


@pytest.mark.django_db
def test_an_open_gold_set_is_not_exported() -> None:
    gold_set, owner = make_gold_set([TEXTS])

    with pytest.raises(GoldSetNotFrozenError):
        export_gold_set(gold_set, owner)


@pytest.mark.django_db
def test_a_gold_set_whose_documents_are_all_gone_is_not_exported() -> None:
    gold_set, first, *_ = exported()
    for chosen in gold_documents(gold_set):
        delete(chosen.document, first)

    with pytest.raises(NoDocumentLeftError):
        export_gold_set(gold_set, first)


@pytest.mark.django_db
def test_only_an_owner_may_import_and_a_viewer_may_export() -> None:
    gold_set, first, second, content = exported()
    viewer = make_member(gold_set.organisation, Role.VIEWER)

    assert json.loads(export_gold_set(gold_set, viewer)) == content
    for refused in (viewer, second):
        with pytest.raises(CapabilityRequiredError) as refusal:
            import_gold_set(
                gold_set.organisation,
                refused,
                "Copy",
                upload_of(content),
                [first.email, second.email],
            )
        assert refusal.value.capability == Capability.IMPORT_GOLD_SET


@pytest.mark.django_db
def test_neither_export_nor_import_works_outside_an_evaluation_organisation() -> None:
    gold_set, first, second, content = exported()
    gold_set.organisation.is_evaluation = False
    gold_set.organisation.save()

    with pytest.raises(NotEvaluationOrganisationError):
        export_gold_set(gold_set, first)
    with pytest.raises(NotEvaluationOrganisationError):
        import_gold_set(
            gold_set.organisation, first, "Copy", upload_of(content), [first.email, second.email]
        )


# Whose labels


@pytest.mark.django_db
def test_each_labeller_of_the_file_needs_a_different_member_who_may_label() -> None:
    gold_set, first, second, content = exported()
    stranger = make_user()
    viewer = make_member(gold_set.organisation, Role.VIEWER)

    assert "2 labellers and you named 1" in refused_with(gold_set, content, [first])[0]
    assert stranger.email in refused_with(gold_set, content, [first, stranger])[0]
    assert viewer.email in refused_with(gold_set, content, [first, viewer])[0]
    assert "different member" in refused_with(gold_set, content, [first, first])[0]
    second.is_active = False
    second.save()
    assert second.email in refused_with(gold_set, content, [first, second])[0]


# What matches nothing


def _label(content: dict[str, Any]) -> dict[str, Any]:
    label: dict[str, Any] = content["labellers"][0]["labels"][0]
    return label


UNMATCHED: dict[str, tuple[Callable[[dict[str, Any]], object], str]] = {
    "text hash": (lambda content: _label(content).update(text_hash=MISSING), MISSING),
    "occurrence": (lambda content: _label(content).update(occurrence=9), "occurrence 9"),
    "requirement of a label": (
        lambda content: _label(content).update(requirement="example:gone"),
        "example:gone",
    ),
    "requirement of a mark": (
        lambda content: content["labellers"][1]["readings"][0].update(requirement="example:gone"),
        "example:gone",
    ),
    "document of a mark": (
        lambda content: content["labellers"][1]["readings"][0].update(document=MISSING),
        MISSING,
    ),
    "document of the set": (lambda content: content["documents"].append(MISSING), MISSING),
    "catalogue version": (
        lambda content: content["catalogue"].update(bundle_hash=MISSING),
        "not published here",
    ),
    "label given twice": (
        lambda content: content["labellers"][0]["labels"].append(_label(content)),
        "twice",
    ),
    "document given twice": (
        lambda content: content["documents"].append(content["documents"][0]),
        "twice",
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize(("edit", "named"), UNMATCHED.values(), ids=UNMATCHED.keys())
def test_what_matches_nothing_here_is_reported_and_refuses_the_file(
    edit: Callable[[dict[str, Any]], object], named: str
) -> None:
    gold_set, first, second, content = exported()
    edit(content)

    (problem,) = refused_with(gold_set, content, [first, second])

    assert named in problem


@pytest.mark.django_db
def test_every_problem_of_a_file_is_reported_and_a_long_list_is_counted() -> None:
    gold_set, first, second, content = exported()
    content["labellers"][1]["labels"] = [
        {**_label(content), "occurrence": number} for number in range(10, 70)
    ]

    problems = refused_with(gold_set, content, [first, second])

    assert "occurrence 10" in problems[0]
    assert problems[-1] == "and 10 more."


@pytest.mark.django_db
def test_a_document_only_another_organisation_holds_is_reported_missing() -> None:
    gold_set, *_, content = exported()
    other, owner = make_gold_set([TEXTS])
    colleague = make_member(other.organisation, Role.REVIEWER)

    (problem,) = refused_with(other, content, [owner, colleague])

    assert gold_documents(gold_set)[0].document.sha256 in problem


# The file's shape


MALFORMED: dict[str, tuple[bytes, str]] = {
    "not JSON": (b"\x00\xff", "Invalid JSON"),
    "too deep": (b"[" * 100_000, "Invalid JSON"),
    "another shape": (b'{"labels": []}', "labels: Extra inputs"),
    "another format": (b'{"format": "kanon-gold-set-9"}', "format: "),
    "a list": (b"[]", "object"),
}


@pytest.mark.django_db
@pytest.mark.parametrize(("content", "named"), MALFORMED.values(), ids=MALFORMED.keys())
def test_a_malformed_file_is_refused_with_a_reason(content: bytes, named: str) -> None:
    gold_set, owner = make_gold_set([TEXTS])

    with pytest.raises(GoldSetFileError, match=named):
        import_gold_set(
            gold_set.organisation,
            owner,
            "Copy",
            SimpleUploadedFile("gold-set.json", content),
            [owner.email],
        )


@pytest.mark.django_db
def test_an_unknown_key_or_a_value_of_another_type_is_refused() -> None:
    gold_set, first, second, content = exported()
    _label(content).update(score=0.9, occurrence="1")

    problems = refused_with(gold_set, content, [first, second])

    assert [problem.split(":")[0] for problem in problems] == [
        "labellers.0.labels.0.occurrence",
        "labellers.0.labels.0.score",
    ]


MANY = 50_000
UNKNOWN_KEYS = {f"key {number}": 0 for number in range(MANY)}
WRONG_THROUGHOUT: dict[str, dict[str, Any]] = {
    "labels": {"labellers": [{"readings": [], "labels": [{}] * MANY}]},
    "readings": {"labellers": [{"readings": [{}] * MANY, "labels": []}]},
    "labellers": {"labellers": [{}] * MANY},
    "documents": {"documents": [0] * MANY},
    "unknown keys of the file": UNKNOWN_KEYS,
    "unknown keys of a label": {"labellers": [{"readings": [], "labels": [UNKNOWN_KEYS]}]},
}


@pytest.mark.parametrize("content", WRONG_THROUGHOUT.values(), ids=WRONG_THROUGHOUT.keys())
def test_the_errors_collected_do_not_grow_with_the_wrong_entries_of_a_file(
    content: dict[str, Any],
) -> None:
    """Counted where pydantic holds them, which is what costs memory, not in the list shown."""
    with pytest.raises(GoldSetFileError) as refusal:
        gold_set_file.read(upload_of(content))

    assert isinstance(refusal.value.__cause__, ValidationError)
    assert refusal.value.__cause__.error_count() <= 10


def test_a_file_over_the_size_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gold_set_file, "MAX_BYTES", 10)

    with pytest.raises(GoldSetFileTooLargeError, match="10"):
        gold_set_file.read(SimpleUploadedFile("gold-set.json", b"x" * 11))
