"""Signing off a record through the service: who may, what a decision is bound to, its event."""

import hashlib
from pathlib import Path

import pytest

from kanon.accounts.models import User
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.errors import (
    NoteRequiredError,
    OwnUploadError,
    RecordChangedError,
    ValidatorRequiredError,
)
from kanon.catalogue.models import (
    NationalLayerVersion,
    NationalProvision,
    Requirement,
    ValidationDecision,
    ValidationState,
    Verdict,
)
from kanon.catalogue.selectors import source_hash, validation_state
from kanon.catalogue.services.import_bundle import ImportResult
from kanon.catalogue.services.validate import Reading, decide, may_decide, reading_of
from kanon_catalogue.wire import Outcome
from tests.factories import import_catalogue, make_user, make_validator
from tests.kanon_catalogue.fixture_bundle import minimal_copy, replace_in, without_layers

ART1 = "example:art1"
PROVISION = "xx:example-law:s5"


def art1() -> Requirement:
    return Requirement.objects.get(catalogue_version=import_catalogue().catalogue_version, key=ART1)


@pytest.mark.django_db
def test_a_decision_records_the_verdict_on_the_records_current_hash() -> None:
    requirement = art1()
    validator = make_validator()

    decision = decide(requirement, Verdict.ACCEPTED, "", validator, reading_of(requirement))

    assert (decision.record_type, decision.record_id) == (requirement.record_type, requirement.pk)
    assert decision.content_hash == requirement.content_hash
    assert decision.validator == validator
    assert validation_state(requirement) == ValidationState.ACCEPTED


@pytest.mark.django_db
def test_a_decision_stays_bound_to_the_hash_at_decision_time(tmp_path: Path) -> None:
    uploader = make_user(is_staff=True)
    root = minimal_copy(tmp_path)
    requirement = Requirement.objects.get(
        catalogue_version=import_catalogue(root, uploader).catalogue_version, key=ART1
    )
    decision = decide(requirement, Verdict.ACCEPTED, "", make_validator(), reading_of(requirement))
    replace_in(root, "requirements/art1.yaml", "it\n    operates", "it\n    operates,")
    import_catalogue(root, uploader)

    changed = Requirement.objects.get(pk=requirement.pk)
    stored = ValidationDecision.objects.get(pk=decision.pk)
    assert stored.content_hash == requirement.content_hash != changed.content_hash
    assert validation_state(changed) == ValidationState.UNVALIDATED


@pytest.mark.django_db
def test_a_record_whose_text_changed_under_the_validator_is_refused() -> None:
    requirement = art1()
    # The page showed a text whose hash the stored record no longer has: a re-import replaced it.
    stale = Reading("0" * 64, source_hash(requirement))

    with pytest.raises(RecordChangedError):
        decide(requirement, Verdict.ACCEPTED, "", make_validator(), stale)

    assert not ValidationDecision.objects.exists()


@pytest.mark.django_db
def test_the_uploader_cannot_validate_their_own_upload() -> None:
    uploader = make_validator()
    result = import_catalogue(uploaded_by=uploader)
    requirement = Requirement.objects.get(catalogue_version=result.catalogue_version, key=ART1)
    provision = NationalProvision.objects.filter(layer_version=result.layers[0].layer_version)[0]

    for record in (requirement, provision):
        with pytest.raises(OwnUploadError):
            decide(record, Verdict.ACCEPTED, "", uploader, reading_of(record))

    assert not may_decide(uploader, requirement)
    assert may_decide(make_validator(), requirement)
    assert not ValidationDecision.objects.exists()


def provision_of(result: ImportResult) -> NationalProvision:
    return NationalProvision.objects.get(
        layer_version=result.layers[0].layer_version, key=PROVISION
    )


@pytest.mark.django_db
def test_an_earlier_uploader_of_a_layer_removed_and_pushed_again_stays_barred(
    tmp_path: Path,
) -> None:
    earlier, later = make_validator(), make_validator()
    first = import_catalogue(uploaded_by=earlier).layers[0].layer_version
    import_catalogue(without_layers(tmp_path / "removed"), later)
    assert not NationalLayerVersion.objects.exists()
    pushed_again = import_catalogue(uploaded_by=later)
    provision = provision_of(pushed_again)
    assert pushed_again.layers[0].layer_version.pk != first.pk

    with pytest.raises(OwnUploadError):
        decide(provision, Verdict.ACCEPTED, "", earlier, reading_of(provision))

    assert not may_decide(earlier, provision)
    assert may_decide(make_validator(), provision)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        ("catalogue.yaml", "framework: example", "framework: another"),
        ("national/xx/layer.yaml", 'version: "0.1"', 'version: "0.2"'),
    ],
    ids=["framework", "version"],
)
def test_the_uploader_of_a_layer_may_validate_a_layer_of_another_identity(
    tmp_path: Path, file: str, old: str, new: str
) -> None:
    uploader, other = make_validator(), make_user(is_staff=True)
    import_catalogue(uploaded_by=uploader)
    root = minimal_copy(tmp_path)
    replace_in(root, file, old, new)

    assert may_decide(uploader, provision_of(import_catalogue(root, other)))


@pytest.mark.django_db
def test_the_bar_on_a_layers_uploader_holds_on_another_version_of_the_catalogue(
    tmp_path: Path,
) -> None:
    uploader, other = make_validator(), make_user(is_staff=True)
    import_catalogue(uploaded_by=uploader)
    root = minimal_copy(tmp_path)
    replace_in(root, "catalogue.yaml", 'version: "0.1"', 'version: "0.2"')

    assert not may_decide(uploader, provision_of(import_catalogue(root, other)))


@pytest.mark.django_db
@pytest.mark.parametrize("note", ["", "  \n "])
def test_reject_without_a_note_is_refused(note: str) -> None:
    requirement = art1()

    with pytest.raises(NoteRequiredError):
        decide(requirement, Verdict.REJECTED, note, make_validator(), reading_of(requirement))

    assert not ValidationDecision.objects.exists()


@pytest.mark.django_db
def test_a_rejection_keeps_its_note() -> None:
    requirement = art1()

    decision = decide(
        requirement,
        Verdict.REJECTED,
        " Not in the source. ",
        make_validator(),
        reading_of(requirement),
    )

    assert decision.note == "Not in the source."


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("is_staff", "is_validator", "is_active"),
    [(True, False, True), (False, True, True), (True, True, False)],
)
def test_only_active_staff_validators_can_decide(
    *, is_staff: bool, is_validator: bool, is_active: bool
) -> None:
    requirement = art1()
    actor = make_user(is_staff=is_staff, is_validator=is_validator, is_active=is_active)

    with pytest.raises(ValidatorRequiredError):
        decide(requirement, Verdict.ACCEPTED, "", actor, reading_of(requirement))

    assert not may_decide(actor, requirement)


@pytest.mark.django_db
def test_every_decision_leaves_an_audit_event() -> None:
    requirement = art1()
    validator = make_validator()

    accepted = decide(requirement, Verdict.ACCEPTED, "", validator, reading_of(requirement))
    rejected = decide(
        requirement,
        Verdict.REJECTED,
        "On reflection, cut short.",
        validator,
        reading_of(requirement),
    )

    events = AuditEvent.objects.filter(action=actions.VALIDATION_DECISION_RECORDED).order_by("id")
    assert [event.target_id for event in events] == [str(accepted.pk), str(rejected.pk)]
    assert events[0].actor == validator
    assert events[0].organisation is None
    assert events[0].data == {
        "record_type": "requirement",
        "key": ART1,
        "content_hash": requirement.content_hash,
        "source_hash": source_hash(requirement),
        "verdict": "accepted",
    }


def accepted_art1(root: Path, uploader: User) -> Requirement:
    """art1 of the bundle at `root`, imported by `uploader` and accepted by another validator."""
    version = import_catalogue(root, uploader).catalogue_version
    requirement = Requirement.objects.get(catalogue_version=version, key=ART1)
    decide(requirement, Verdict.ACCEPTED, "", make_validator(), reading_of(requirement))
    return requirement


def reimported_art1(root: Path, uploader: User) -> Requirement:
    result = import_catalogue(root, uploader)
    return Requirement.objects.select_related("source").get(
        catalogue_version=result.catalogue_version, key=ART1
    )


@pytest.mark.django_db
def test_a_changed_source_url_makes_the_records_quoting_it_unvalidated(tmp_path: Path) -> None:
    uploader = make_user(is_staff=True)
    root = minimal_copy(tmp_path)
    requirement = accepted_art1(root, uploader)
    replace_in(
        root,
        "sources/example-act.yaml",
        'url: "https://example.org/example-act"',
        'url: "http://unofficial-mirror.example.net/copy"',
    )

    changed = reimported_art1(root, uploader)

    assert changed.pk == requirement.pk
    assert changed.content_hash == requirement.content_hash
    assert validation_state(changed) == ValidationState.UNVALIDATED


@pytest.mark.django_db
def test_a_changed_snapshot_makes_the_records_quoting_it_unvalidated(tmp_path: Path) -> None:
    uploader = make_user(is_staff=True)
    root = minimal_copy(tmp_path)
    requirement = accepted_art1(root, uploader)
    snapshot = root / "snapshots/example-act.txt"
    old_sha256 = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    snapshot.write_bytes(snapshot.read_bytes() + b"\nAn unrelated closing paragraph.\n")
    new_sha256 = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    replace_in(root, "sources/example-act.yaml", old_sha256, new_sha256)

    changed = reimported_art1(root, uploader)

    assert changed.content_hash == requirement.content_hash
    assert validation_state(changed) == ValidationState.UNVALIDATED


@pytest.mark.django_db
def test_a_reimport_with_an_unchanged_source_keeps_the_decision(tmp_path: Path) -> None:
    uploader = make_user(is_staff=True)
    root = minimal_copy(tmp_path)
    accepted_art1(root, uploader)
    replace_in(root, "requirements/art2.yaml", '"Incident reporting"', '"Reporting incidents"')

    assert validation_state(reimported_art1(root, uploader)) == ValidationState.ACCEPTED


@pytest.mark.django_db
def test_a_record_whose_source_changed_under_the_validator_is_refused() -> None:
    requirement = art1()
    stale = Reading(requirement.content_hash, "0" * 64)

    with pytest.raises(RecordChangedError):
        decide(requirement, Verdict.ACCEPTED, "", make_validator(), stale)

    assert not ValidationDecision.objects.exists()


@pytest.mark.django_db
def test_a_decision_records_the_source_hash_the_validator_read() -> None:
    requirement = art1()

    decision = decide(requirement, Verdict.ACCEPTED, "", make_validator(), reading_of(requirement))

    assert decision.source_hash == requirement.source.content_hash != ""


@pytest.mark.django_db
def test_an_earlier_uploader_cannot_validate_after_another_user_replaced_the_draft(
    tmp_path: Path,
) -> None:
    first, second = make_validator(), make_validator()
    import_catalogue(uploaded_by=first)
    result = import_catalogue(changed_art2_title(tmp_path), second)
    requirement = Requirement.objects.get(catalogue_version=result.catalogue_version, key=ART1)

    for uploader in (first, second):
        with pytest.raises(OwnUploadError):
            decide(requirement, Verdict.ACCEPTED, "", uploader, reading_of(requirement))
        assert not may_decide(uploader, requirement)
    assert not ValidationDecision.objects.exists()


@pytest.mark.django_db
def test_an_earlier_uploader_cannot_validate_a_layer_another_user_replaced(
    tmp_path: Path,
) -> None:
    first, second = make_validator(), make_validator()
    import_catalogue(uploaded_by=first)
    root = minimal_copy(tmp_path)
    replace_in(
        root,
        "national/xx/provisions/art1.yaml",
        "Operators keep and review a list of their systems.",
        "Operators keep a list of their systems and review it.",
    )
    result = import_catalogue(root, second)
    [layer] = result.layers
    provision = NationalProvision.objects.get(layer_version=layer.layer_version, key=PROVISION)

    assert (result.outcome, layer.outcome) == (Outcome.UNCHANGED, Outcome.REPLACED)
    with pytest.raises(OwnUploadError):
        decide(provision, Verdict.ACCEPTED, "", first, reading_of(provision))
    assert not may_decide(first, provision)
    assert may_decide(make_validator(), provision)


def changed_art2_title(tmp_path: Path) -> Path:
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art2.yaml", '"Incident reporting"', '"Reporting incidents"')
    return root
