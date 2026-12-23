"""Withdrawing a version, and the one published layer per Member State that publishing keeps."""

from pathlib import Path

import pytest
from django.forms.models import model_to_dict

from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.errors import (
    NotDraftError,
    NotPublishedError,
    ReplacedLayerChangedError,
    UnvalidatedCountMismatchError,
    ValidatorRequiredError,
)
from kanon.catalogue.models import CatalogueVersion, NationalLayerVersion, VersionState
from kanon.catalogue.services.import_bundle import ImportResult
from kanon.catalogue.services.publish import publish, replaced_layer
from kanon.catalogue.services.withdraw import withdraw
from tests.factories import import_catalogue, make_user, make_validator, publish_counted
from tests.kanon_catalogue.fixture_bundle import add_layer_yy, layer_version_copy, minimal_copy


def published_catalogue_and_layer() -> ImportResult:
    result = import_catalogue()
    publish_counted(result.catalogue_version)
    publish_counted(result.layers[0].layer_version)
    return result


def draft_layer(tmp_path: Path, version: str) -> NationalLayerVersion:
    """A second layer version of XX on the minimal catalogue version, as a draft."""
    return import_catalogue(layer_version_copy(tmp_path, version)).layers[0].layer_version


def stored_state(version: CatalogueVersion | NationalLayerVersion) -> str:
    return type(version).objects.get(pk=version.pk).state


# The withdraw service


@pytest.mark.django_db
def test_a_validator_withdraws_a_published_catalogue_version_with_an_audit_event() -> None:
    version = published_catalogue_and_layer().catalogue_version
    validator = make_validator()

    withdrawn = withdraw(version, validator)

    assert (withdrawn.state, stored_state(version)) == (VersionState.WITHDRAWN,) * 2
    event = AuditEvent.objects.get(action=actions.CATALOGUE_VERSION_WITHDRAWN)
    assert (event.actor, event.target_id) == (validator, str(version.pk))
    assert event.data == {"hash": version.bundle_hash}


@pytest.mark.django_db
def test_a_validator_withdraws_a_published_national_layer_with_an_audit_event() -> None:
    result = published_catalogue_and_layer()
    layer = result.layers[0].layer_version

    withdraw(layer, make_validator())

    assert stored_state(layer) == VersionState.WITHDRAWN
    assert stored_state(result.catalogue_version) == VersionState.PUBLISHED
    event = AuditEvent.objects.get(action=actions.NATIONAL_LAYER_VERSION_WITHDRAWN)
    assert event.target_id == str(layer.pk)


@pytest.mark.django_db
def test_withdrawal_changes_nothing_but_the_state() -> None:
    version = published_catalogue_and_layer().catalogue_version
    before = model_to_dict(CatalogueVersion.objects.get(pk=version.pk))

    withdraw(version, make_validator())

    after = model_to_dict(CatalogueVersion.objects.get(pk=version.pk))
    assert after == {**before, "state": VersionState.WITHDRAWN}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("is_staff", "is_validator", "is_active"),
    [(False, True, True), (True, False, True), (True, True, False)],
)
def test_only_active_staff_validators_can_withdraw(
    *, is_staff: bool, is_validator: bool, is_active: bool
) -> None:
    version = published_catalogue_and_layer().catalogue_version
    actor = make_user(is_staff=is_staff, is_validator=is_validator, is_active=is_active)

    with pytest.raises(ValidatorRequiredError):
        withdraw(version, actor)

    assert stored_state(version) == VersionState.PUBLISHED
    assert not AuditEvent.objects.filter(action=actions.CATALOGUE_VERSION_WITHDRAWN).exists()


@pytest.mark.django_db
def test_a_draft_cannot_be_withdrawn() -> None:
    version = import_catalogue().catalogue_version

    with pytest.raises(NotPublishedError):
        withdraw(version, make_validator())

    assert stored_state(version) == VersionState.DRAFT


@pytest.mark.django_db
def test_a_withdrawn_version_is_neither_withdrawn_again_nor_published_again() -> None:
    layer = published_catalogue_and_layer().layers[0].layer_version
    withdraw(layer, make_validator())

    with pytest.raises(NotPublishedError):
        withdraw(layer, make_validator())
    with pytest.raises(NotDraftError):
        publish(layer, make_validator())

    assert stored_state(layer) == VersionState.WITHDRAWN
    assert AuditEvent.objects.filter(action=actions.NATIONAL_LAYER_VERSION_WITHDRAWN).count() == 1


# One published layer per Member State


@pytest.mark.django_db
def test_publishing_a_corrected_layer_withdraws_the_one_published_before(tmp_path: Path) -> None:
    result = published_catalogue_and_layer()
    first = result.layers[0].layer_version
    corrected = draft_layer(tmp_path, "0.2")
    validator = make_validator()

    publish_counted(corrected, validator)

    assert stored_state(first) == VersionState.WITHDRAWN
    assert stored_state(corrected) == VersionState.PUBLISHED
    assert replaced_layer(draft_layer(tmp_path / "next", "0.3")) == corrected
    withdrawn = AuditEvent.objects.get(action=actions.NATIONAL_LAYER_VERSION_WITHDRAWN)
    assert (withdrawn.actor, withdrawn.target_id) == (validator, str(first.pk))
    assert withdrawn.data == {"hash": first.bundle_hash, "replaced_by": "0.2"}
    published = AuditEvent.objects.filter(action=actions.NATIONAL_LAYER_VERSION_PUBLISHED).last()
    assert published is not None
    assert published.data["replaces"] == "0.1"


@pytest.mark.django_db
def test_a_refused_publication_leaves_the_published_layer_published(tmp_path: Path) -> None:
    first = published_catalogue_and_layer().layers[0].layer_version
    corrected = draft_layer(tmp_path, "0.2")

    with pytest.raises(UnvalidatedCountMismatchError):
        publish(corrected, make_validator(), acknowledge_unvalidated=0)

    assert stored_state(first) == VersionState.PUBLISHED
    assert stored_state(corrected) == VersionState.DRAFT
    assert not AuditEvent.objects.filter(action=actions.NATIONAL_LAYER_VERSION_WITHDRAWN).exists()


@pytest.mark.django_db
def test_a_publication_that_would_withdraw_another_layer_than_named_is_refused(
    tmp_path: Path,
) -> None:
    first = published_catalogue_and_layer().layers[0].layer_version
    corrected = draft_layer(tmp_path, "0.2")

    with pytest.raises(ReplacedLayerChangedError, match="named no layer"):
        publish(corrected, make_validator(), acknowledge_unvalidated=2)
    with pytest.raises(ReplacedLayerChangedError, match=r"named 0\.0 .* now withdraw 0\.1"):
        publish(corrected, make_validator(), acknowledge_unvalidated=2, withdraws="0.0")

    assert stored_state(first) == VersionState.PUBLISHED
    assert stored_state(corrected) == VersionState.DRAFT
    assert not AuditEvent.objects.filter(action=actions.NATIONAL_LAYER_VERSION_WITHDRAWN).exists()


@pytest.mark.django_db
def test_publish_returns_the_layer_it_withdrew(tmp_path: Path) -> None:
    first = published_catalogue_and_layer().layers[0].layer_version
    corrected = draft_layer(tmp_path, "0.2")

    publication = publish(
        corrected, make_validator(), acknowledge_unvalidated=2, withdraws=first.version
    )

    assert (publication.published, publication.withdrew) == (corrected, first)


@pytest.mark.django_db
def test_publishing_a_layer_leaves_the_layers_of_other_member_states_published(
    tmp_path: Path,
) -> None:
    root = minimal_copy(tmp_path)
    add_layer_yy(root)
    result = import_catalogue(root)
    publish_counted(result.catalogue_version)
    layers = {layer.layer_version.member_state: layer.layer_version for layer in result.layers}

    publish_counted(layers["XX"])
    publish_counted(layers["YY"])

    assert {stored_state(layer) for layer in layers.values()} == {VersionState.PUBLISHED}
    assert not AuditEvent.objects.filter(action=actions.NATIONAL_LAYER_VERSION_WITHDRAWN).exists()


@pytest.mark.django_db
def test_a_member_state_without_a_published_layer_has_none() -> None:
    result = import_catalogue()
    publish_counted(result.catalogue_version)

    assert replaced_layer(result.layers[0].layer_version) is None
