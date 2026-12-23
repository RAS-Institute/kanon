"""Publication and withdrawal on the version page, through HTTP."""

from pathlib import Path

import pytest
from django.test import Client
from django.urls import reverse

from kanon.accounts.models import User
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.forms import PublishForm
from kanon.catalogue.models import CatalogueVersion, NationalLayerVersion, Verdict, VersionState
from kanon.catalogue.selectors import evidence_examples_of, requirements_of
from tests.factories import (
    import_catalogue,
    make_member,
    make_organisation,
    make_user,
    make_validation_decision,
    make_validator,
    publish_counted,
    version_url,
)
from tests.kanon_catalogue.fixture_bundle import layer_version_copy


def layer_url(name: str, layer: NationalLayerVersion) -> str:
    catalogue = layer.catalogue_version
    args = [catalogue.framework, catalogue.version, layer.member_state, layer.version]
    return reverse(name, args=args)


def withdraw_catalogue_url(version: CatalogueVersion) -> str:
    return reverse("catalogue:withdraw-catalogue", args=[version.framework, version.version])


def logged_in(client: Client, user: User) -> User:
    client.force_login(user)
    return user


def state_of(version: CatalogueVersion | NationalLayerVersion) -> str:
    return type(version).objects.get(pk=version.pk).state


@pytest.mark.django_db
def test_the_page_renders_the_publish_field_from_the_publish_form(client: Client) -> None:
    result = import_catalogue()
    version = result.catalogue_version
    logged_in(client, make_validator())

    page = client.get(version_url(version)).content.decode()

    form = PublishForm(unvalidated=3, auto_id=f"catalogueversion-{version.pk}-%s")
    assert str(form["acknowledge_unvalidated"]) in page
    assert 'required id="catalogueversion' in page
    assert "3 records are unvalidated. Type 3 to publish them unvalidated:" in page


@pytest.mark.django_db
def test_a_version_with_nothing_unvalidated_asks_for_no_count(client: Client) -> None:
    version = import_catalogue().catalogue_version
    for requirement in requirements_of(version):
        make_validation_decision(requirement, Verdict.ACCEPTED)
    for example in evidence_examples_of(version):
        make_validation_decision(example, Verdict.ACCEPTED)
    logged_in(client, make_validator())

    page = client.get(version_url(version)).content.decode()
    client.post(reverse("catalogue:publish-catalogue", args=[version.framework, "0.1"]), {})

    assert f"catalogueversion-{version.pk}-acknowledge_unvalidated" not in page
    assert state_of(version) == VersionState.PUBLISHED


@pytest.mark.django_db
def test_the_publish_confirmation_names_the_layer_it_withdraws(
    client: Client, tmp_path: Path
) -> None:
    result = import_catalogue()
    publish_counted(result.catalogue_version)
    publish_counted(result.layers[0].layer_version)
    import_catalogue(layer_version_copy(tmp_path, "0.2"))
    logged_in(client, make_validator())

    page = client.get(version_url(result.catalogue_version)).content.decode()

    assert "Publishing this layer withdraws XX 0.1 on example 0.1, which is published now" in page


@pytest.mark.django_db
def test_publishing_a_corrected_layer_over_http_withdraws_the_one_before(
    client: Client, tmp_path: Path
) -> None:
    result = import_catalogue()
    publish_counted(result.catalogue_version)
    first = result.layers[0].layer_version
    publish_counted(first)
    corrected = import_catalogue(layer_version_copy(tmp_path, "0.2")).layers[0].layer_version
    logged_in(client, make_validator())

    response = client.post(
        layer_url("catalogue:publish-layer", corrected),
        {"acknowledge_unvalidated": "2", "withdraws": "0.1"},
        follow=True,
    )

    assert (state_of(first), state_of(corrected)) == (
        VersionState.WITHDRAWN,
        VersionState.PUBLISHED,
    )
    assert "and withdrew XX 0.1" in response.content.decode()


@pytest.mark.django_db
def test_the_publish_form_carries_the_layer_the_page_names(client: Client, tmp_path: Path) -> None:
    result = import_catalogue()
    publish_counted(result.catalogue_version)
    publish_counted(result.layers[0].layer_version)
    corrected = import_catalogue(layer_version_copy(tmp_path, "0.2")).layers[0].layer_version
    logged_in(client, make_validator())

    page = client.get(version_url(result.catalogue_version)).content.decode()

    hidden = f'name="withdraws" value="0.1" id="nationallayerversion-{corrected.pk}-withdraws"'
    assert hidden in page


@pytest.mark.django_db
def test_a_publication_is_refused_when_another_layer_was_published_since_the_page(
    client: Client, tmp_path: Path
) -> None:
    result = import_catalogue()
    publish_counted(result.catalogue_version)
    first = result.layers[0].layer_version
    publish_counted(first)
    shown = import_catalogue(layer_version_copy(tmp_path / "a", "0.2")).layers[0].layer_version
    logged_in(client, make_validator())
    client.get(version_url(result.catalogue_version))
    meanwhile = import_catalogue(layer_version_copy(tmp_path / "b", "0.3")).layers[0].layer_version
    publish_counted(meanwhile)

    response = client.post(
        layer_url("catalogue:publish-layer", shown),
        {"acknowledge_unvalidated": "2", "withdraws": "0.1"},
        follow=True,
    )

    assert "The page named 0.1 as the layer this publication withdraws" in (
        response.content.decode()
    )
    assert (state_of(first), state_of(meanwhile), state_of(shown)) == (
        VersionState.WITHDRAWN,
        VersionState.PUBLISHED,
        VersionState.DRAFT,
    )


@pytest.mark.django_db
def test_a_validator_withdraws_a_published_layer_once_they_confirm(client: Client) -> None:
    result = import_catalogue()
    publish_counted(result.catalogue_version)
    layer = result.layers[0].layer_version
    publish_counted(layer)
    logged_in(client, make_validator())
    page = client.get(version_url(result.catalogue_version)).content.decode()

    client.post(layer_url("catalogue:withdraw-layer", layer), {})
    unconfirmed = state_of(layer)
    client.post(layer_url("catalogue:withdraw-layer", layer), {"confirm": "on"})

    assert layer_url("catalogue:withdraw-layer", layer) in page
    assert "A withdrawn version is never published again" in page
    assert unconfirmed == VersionState.PUBLISHED
    assert state_of(layer) == VersionState.WITHDRAWN
    assert AuditEvent.objects.filter(action=actions.NATIONAL_LAYER_VERSION_WITHDRAWN).count() == 1


@pytest.mark.django_db
def test_a_withdrawn_catalogue_version_leaves_the_browser(client: Client) -> None:
    version = import_catalogue().catalogue_version
    publish_counted(version)
    logged_in(client, make_validator())

    client.post(withdraw_catalogue_url(version), {"confirm": "on"})
    logged_in(client, make_member(make_organisation(), Role.VIEWER))
    browse = reverse("catalogue:browse-version", args=[version.framework, version.version])

    assert state_of(version) == VersionState.WITHDRAWN
    assert client.get(browse).status_code == 404


@pytest.mark.django_db
def test_withdrawing_a_draft_over_http_is_refused_with_a_message(client: Client) -> None:
    version = import_catalogue().catalogue_version
    logged_in(client, make_validator())

    response = client.post(withdraw_catalogue_url(version), {"confirm": "on"}, follow=True)

    assert state_of(version) == VersionState.DRAFT
    assert "is not published, so it cannot be withdrawn" in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("is_staff", "is_validator"),
    [(True, False), (False, True), (False, False)],
    ids=["staff-not-validator", "validator-not-staff", "organisation-user"],
)
def test_a_non_validator_gets_403_on_withdrawal(
    client: Client, *, is_staff: bool, is_validator: bool
) -> None:
    result = import_catalogue()
    publish_counted(result.catalogue_version)
    layer = result.layers[0].layer_version
    publish_counted(layer)
    logged_in(client, make_user(is_staff=is_staff, is_validator=is_validator))

    responses = [
        client.post(withdraw_catalogue_url(result.catalogue_version), {"confirm": "on"}),
        client.post(layer_url("catalogue:withdraw-layer", layer), {"confirm": "on"}),
    ]

    assert [response.status_code for response in responses] == [403, 403]
    assert {state_of(result.catalogue_version), state_of(layer)} == {VersionState.PUBLISHED}
