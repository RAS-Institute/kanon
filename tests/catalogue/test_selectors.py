"""A record's validation state is its latest decision on its current text; a version counts them."""

import pytest

from kanon.catalogue.models import (
    NationalProvision,
    Requirement,
    ValidationDecision,
    ValidationState,
    Verdict,
)
from kanon.catalogue.selectors import (
    VersionSummary,
    records_of_catalogue,
    validated_records,
    validation_state,
    version_summary,
    visible_layers,
    visible_versions,
)
from tests.factories import (
    import_catalogue,
    make_user,
    make_validation_decision,
    make_validator,
)


@pytest.mark.django_db
def test_a_record_without_a_decision_is_unvalidated() -> None:
    import_catalogue()

    assert validation_state(Requirement.objects.get(key="example:art1")) is (
        ValidationState.UNVALIDATED
    )


@pytest.mark.django_db
def test_the_latest_decision_on_the_current_text_decides_the_state() -> None:
    import_catalogue()
    requirement = Requirement.objects.get(key="example:art1")
    make_validation_decision(requirement, Verdict.ACCEPTED)
    make_validation_decision(requirement, Verdict.REJECTED, note="Wrong article.")

    assert validation_state(requirement) is ValidationState.REJECTED


@pytest.mark.django_db
def test_a_decision_on_other_text_does_not_apply() -> None:
    import_catalogue()
    requirement = Requirement.objects.get(key="example:art1")
    ValidationDecision.objects.create(
        record_type=requirement.record_type,
        record_id=requirement.pk,
        content_hash="0" * 64,
        verdict=Verdict.ACCEPTED,
        validator=make_validator(),
    )

    assert validation_state(requirement) is ValidationState.UNVALIDATED


@pytest.mark.django_db
def test_a_decision_on_another_record_type_with_the_same_id_does_not_apply() -> None:
    result = import_catalogue()
    provision = NationalProvision.objects.filter(
        layer_version=result.layers[0].layer_version
    ).first()
    assert provision is not None
    ValidationDecision.objects.create(
        record_type=Requirement.record_type,
        record_id=provision.pk,
        content_hash=provision.content_hash,
        verdict=Verdict.ACCEPTED,
        validator=make_validator(),
    )

    assert version_summary(result.layers[0].layer_version).accepted == 0


@pytest.mark.django_db
def test_version_summary_counts_the_records_in_each_state() -> None:
    result = import_catalogue()
    make_validation_decision(Requirement.objects.get(key="example:art1"), Verdict.ACCEPTED)
    make_validation_decision(Requirement.objects.get(key="example:art2"), Verdict.REJECTED)

    assert version_summary(result.catalogue_version) == VersionSummary(
        unvalidated=1, accepted=1, rejected=1
    )
    assert version_summary(result.layers[0].layer_version) == VersionSummary(
        unvalidated=2, accepted=0, rejected=0
    )


@pytest.mark.django_db
def test_the_api_and_the_pages_list_a_versions_records_in_one_order() -> None:
    result = import_catalogue()
    version, layer = result.catalogue_version, result.layers[0].layer_version

    read = [validation.record.key for validation in records_of_catalogue(version, [layer])]

    assert read == [
        *(record.key for record in validated_records(version)),
        *(record.key for record in validated_records(layer)),
    ]
    assert read == [
        "example:art1",
        "example:art1:ev-001",
        "example:art2",
        "xx:example-law:s5",
        "xx:art2:none-found",
    ]


@pytest.mark.django_db
def test_a_decision_on_a_record_against_an_earlier_source_no_longer_applies() -> None:
    import_catalogue()
    requirement = Requirement.objects.get(key="example:art1")
    ValidationDecision.objects.create(
        record_type=requirement.record_type,
        record_id=requirement.pk,
        content_hash=requirement.content_hash,
        source_hash="0" * 64,
        verdict=Verdict.ACCEPTED,
        validator=make_validator(),
    )

    assert validation_state(requirement) is ValidationState.UNVALIDATED
    assert version_summary(requirement.catalogue_version).accepted == 0


@pytest.mark.django_db
def test_a_deactivated_staff_user_is_shown_no_draft_version_or_layer() -> None:
    """Drafts are for active staff, by the one statement of that rule."""
    version = import_catalogue().catalogue_version
    former_staff = make_user(is_staff=True, is_active=False)

    assert not visible_versions(former_staff).exists()
    assert not visible_layers(version, former_staff).exists()
    assert visible_versions(make_user(is_staff=True)).get() == version
