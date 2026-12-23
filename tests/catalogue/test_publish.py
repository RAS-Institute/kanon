"""Publishing a version: staff validators only, no rejected record, unvalidated ones counted."""

import pytest

from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.errors import (
    CatalogueNotPublishedError,
    NotDraftError,
    RejectedRecordsError,
    UnvalidatedCountMismatchError,
    ValidatorRequiredError,
)
from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    Requirement,
    Verdict,
    VersionState,
)
from kanon.catalogue.selectors import version_summary
from kanon.catalogue.services.publish import may_publish, publish
from tests.factories import import_catalogue, make_user, make_validation_decision, make_validator


def accept_every_record(version: CatalogueVersion) -> None:
    for requirement in Requirement.objects.filter(catalogue_version=version):
        make_validation_decision(requirement, Verdict.ACCEPTED)
    for example in EvidenceExample.objects.filter(requirement__catalogue_version=version):
        make_validation_decision(example, Verdict.ACCEPTED)


@pytest.mark.django_db
def test_a_fully_accepted_version_publishes_without_acknowledgement() -> None:
    version = import_catalogue().catalogue_version
    accept_every_record(version)
    validator = make_validator()

    published = publish(version, validator).published

    stored = CatalogueVersion.objects.get(pk=version.pk)
    assert (published.state, stored.state) == (VersionState.PUBLISHED, VersionState.PUBLISHED)
    assert stored.published_by == validator
    assert stored.published_at is not None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("is_staff", "is_validator", "is_active"),
    [(False, True, True), (True, False, True), (True, True, False)],
)
def test_only_active_staff_validators_can_publish(
    *, is_staff: bool, is_validator: bool, is_active: bool
) -> None:
    version = import_catalogue().catalogue_version
    accept_every_record(version)
    actor = make_user(is_staff=is_staff, is_validator=is_validator, is_active=is_active)

    with pytest.raises(ValidatorRequiredError):
        publish(version, actor)

    assert CatalogueVersion.objects.get(pk=version.pk).state == VersionState.DRAFT


@pytest.mark.django_db
def test_publish_refuses_while_a_record_is_rejected() -> None:
    version = import_catalogue().catalogue_version
    accept_every_record(version)
    make_validation_decision(Requirement.objects.get(key="example:art2"), Verdict.REJECTED)

    with pytest.raises(RejectedRecordsError) as refused:
        publish(version, make_validator())

    assert refused.value.count == 1
    assert CatalogueVersion.objects.get(pk=version.pk).state == VersionState.DRAFT


@pytest.mark.django_db
@pytest.mark.parametrize("acknowledged", [None, 0, 2, 4])
def test_publish_with_unvalidated_records_needs_their_exact_count(
    acknowledged: int | None,
) -> None:
    version = import_catalogue().catalogue_version  # three records, none validated

    with pytest.raises(UnvalidatedCountMismatchError) as refused:
        publish(version, make_validator(), acknowledge_unvalidated=acknowledged)

    assert refused.value.unvalidated == 3
    assert CatalogueVersion.objects.get(pk=version.pk).state == VersionState.DRAFT


@pytest.mark.django_db
def test_the_acknowledged_count_is_recorded_in_the_audit_event() -> None:
    version = import_catalogue().catalogue_version
    make_validation_decision(Requirement.objects.get(key="example:art1"), Verdict.ACCEPTED)
    validator = make_validator()

    publish(version, validator, acknowledge_unvalidated=2)

    event = AuditEvent.objects.get(action=actions.CATALOGUE_VERSION_PUBLISHED)
    assert event.actor == validator
    assert event.data == {
        "hash": version.bundle_hash,
        "accepted": 1,
        "acknowledged_unvalidated": 2,
    }


@pytest.mark.django_db
def test_a_published_version_cannot_be_published_again() -> None:
    version = import_catalogue().catalogue_version
    accept_every_record(version)
    publish(version, make_validator())

    with pytest.raises(NotDraftError):
        publish(version, make_validator())


@pytest.mark.django_db
def test_a_layer_is_published_only_on_a_published_catalogue() -> None:
    result = import_catalogue()
    layer_version = result.layers[0].layer_version

    with pytest.raises(CatalogueNotPublishedError):
        publish(layer_version, make_validator(), acknowledge_unvalidated=2)

    accept_every_record(result.catalogue_version)
    publish(result.catalogue_version, make_validator())
    published = publish(layer_version, make_validator(), acknowledge_unvalidated=2).published
    assert published.state == VersionState.PUBLISHED
    assert AuditEvent.objects.filter(action=actions.NATIONAL_LAYER_VERSION_PUBLISHED).count() == 1


@pytest.mark.django_db
def test_may_publish_says_which_versions_the_publish_button_is_offered_for() -> None:
    result = import_catalogue()
    version, layer = result.catalogue_version, result.layers[0].layer_version
    requirement = Requirement.objects.get(catalogue_version=version, key="example:art1")

    layer_on_draft = may_publish(layer, version_summary(layer))
    draft = may_publish(version, version_summary(version))
    make_validation_decision(requirement, Verdict.REJECTED, note="Cut short.")
    with_rejection = may_publish(version, version_summary(version))

    assert (layer_on_draft, draft, with_rejection) == (False, True, False)
