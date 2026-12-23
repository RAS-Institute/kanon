"""Configuring providers and activating model profiles: staff only, checked and audited."""

import dataclasses
from collections.abc import Callable
from typing import Any

import httpx
import pytest
import respx
from django.db import IntegrityError
from pytest_django.fixtures import Settings

from kanon.accounts.models import User
from kanon.ai import gateway, services
from kanon.ai.errors import (
    AdapterKindUnsupportedError,
    BaseUrlRefusedError,
    ConnectionTestRequiredError,
    DeclaredEndpointChangedError,
    ProfileEndpointChangedError,
    ProviderDisabledError,
    ProviderNameInUseError,
    RegionDeclarationRequiredError,
    ResidencyViolationError,
    StaffRequiredError,
)
from kanon.ai.identity import EmbedProfileIdentity
from kanon.ai.models import AdapterKind, ModelProfile, ModelRole, Provider
from kanon.ai.residency import Region
from kanon.ai.secrets import reveal_api_key
from kanon.ai.services import ProfileDetails, ProviderDetails
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin, declared_origin
from tests.factories import make_model_profile, make_provider, make_user, use_fernet_key

API_KEY = "sk-test-only-not-a-real-key"
# IP literals, which resolve without a network.
PUBLIC_URL = "https://93.184.215.14/v1"
OTHER_PUBLIC_URL = "https://93.184.215.15/v1"
MOVED_LOCAL_URL = "http://127.0.0.2:9999/v1"
LOCAL_DETAILS = ProviderDetails(
    name="Local inference",
    adapter_kind=AdapterKind.OPENAI_COMPATIBLE,
    base_url="http://127.0.0.1:8080/v1",
    is_enabled=True,
)


@pytest.mark.django_db
def test_staff_create_a_provider_and_are_recorded_as_attesting_its_region(
    settings: Settings,
) -> None:
    use_fernet_key(settings)
    staff = make_user(is_staff=True)

    provider = services.create_provider(staff, LOCAL_DETAILS, region=Region.LOCAL, api_key=API_KEY)

    provider.refresh_from_db()
    assert (provider.region, provider.region_attested_by) == (Region.LOCAL, staff)
    assert provider.region_attested_at is not None
    assert reveal_api_key(provider) == API_KEY
    event = AuditEvent.objects.get(action=actions.PROVIDER_CREATED)
    assert (event.actor, event.target_id) == (staff, str(provider.pk))
    assert event.data["has_api_key"] is True
    assert event.data["details"]["base_url"] == LOCAL_DETAILS.base_url


@pytest.mark.django_db
def test_no_audit_event_holds_the_api_key_plain_or_encrypted(settings: Settings) -> None:
    use_fernet_key(settings)
    staff = make_user(is_staff=True)
    provider = services.create_provider(staff, LOCAL_DETAILS, region=Region.LOCAL, api_key=API_KEY)
    services.update_provider(staff, provider, LOCAL_DETAILS, new_api_key=API_KEY + "-2")
    provider.refresh_from_db()

    for event in AuditEvent.objects.all():
        assert API_KEY not in str(event.data)
        assert provider.api_key_encrypted not in str(event.data)
    assert AuditEvent.objects.get(action=actions.PROVIDER_UPDATED).data["api_key_replaced"]


@pytest.mark.django_db
def test_create_provider_refuses_a_base_url_its_region_does_not_allow() -> None:
    with pytest.raises(BaseUrlRefusedError, match="https"):
        services.create_provider(
            make_user(is_staff=True), LOCAL_DETAILS, region=Region.EU, api_key=None
        )

    assert not Provider.objects.exists()


@pytest.mark.django_db
def test_create_provider_refuses_a_name_in_use() -> None:
    make_provider(name=LOCAL_DETAILS.name)

    with pytest.raises(ProviderNameInUseError):
        services.create_provider(None, LOCAL_DETAILS, region=Region.LOCAL, api_key=None)


@pytest.mark.django_db
def test_update_provider_records_each_changed_detail() -> None:
    staff = make_user(is_staff=True)
    provider = services.create_provider(staff, LOCAL_DETAILS, region=Region.LOCAL, api_key=None)
    details = ProviderDetails(
        name="Renamed",
        adapter_kind=LOCAL_DETAILS.adapter_kind,
        base_url=LOCAL_DETAILS.base_url,
        is_enabled=False,
    )

    updated = services.update_provider(staff, provider, details)

    assert (updated.name, updated.is_enabled) == ("Renamed", False)
    event = AuditEvent.objects.get(action=actions.PROVIDER_UPDATED)
    assert event.data["changes"] == {
        "name": {"from": "Local inference", "to": "Renamed"},
        "is_enabled": {"from": True, "to": False},
    }
    assert event.data["api_key_replaced"] is False


@pytest.mark.django_db
def test_update_provider_without_changes_records_nothing() -> None:
    provider = services.create_provider(None, LOCAL_DETAILS, region=Region.LOCAL, api_key=None)

    services.update_provider(None, provider, LOCAL_DETAILS)

    assert not AuditEvent.objects.filter(action=actions.PROVIDER_UPDATED).exists()


@pytest.mark.django_db
def test_update_provider_checks_the_new_base_url_against_the_region_declared_for_it() -> None:
    provider = make_provider(region=Region.LOCAL)
    details = ProviderDetails.of(provider)

    with pytest.raises(BaseUrlRefusedError, match="not publicly routable"):
        services.update_provider(
            None,
            provider,
            ProviderDetails(details.name, details.adapter_kind, "https://10.1.2.3/v1"),
            declared_region=Region.EU,
        )


@pytest.mark.django_db
def test_update_provider_refuses_a_name_in_use() -> None:
    make_provider(name="Taken", region=Region.LOCAL)
    provider = services.create_provider(None, LOCAL_DETAILS, region=Region.LOCAL, api_key=None)
    details = ProviderDetails("Taken", LOCAL_DETAILS.adapter_kind, LOCAL_DETAILS.base_url)

    with pytest.raises(ProviderNameInUseError):
        services.update_provider(None, provider, details)


@pytest.mark.django_db
def test_attest_region_records_who_declared_which_region() -> None:
    staff = make_user(is_staff=True)
    # An IP literal resolves without a network; tests never call one (docs/ARCHITECTURE.md
    # section 6).
    provider = make_provider(region=Region.UNKNOWN, base_url="https://93.184.215.14/v1")

    attested = services.attest_region(staff, provider, Region.EU, base_url=provider.base_url)

    assert (attested.region, attested.region_attested_by) == (Region.EU, staff)
    assert attested.region_attested_at is not None
    event = AuditEvent.objects.get(action=actions.PROVIDER_REGION_ATTESTED)
    assert (event.data["from"], event.data["to"]) == ("unknown", "eu")


@pytest.mark.django_db
def test_attest_region_refuses_eu_for_a_plain_http_local_url() -> None:
    provider = make_provider(region=Region.LOCAL, base_url="http://127.0.0.1:8080/v1")

    with pytest.raises(BaseUrlRefusedError):
        services.attest_region(None, provider, Region.EU, base_url=provider.base_url)

    provider.refresh_from_db()
    assert provider.region == Region.LOCAL


@pytest.mark.django_db
def test_a_region_declared_for_a_base_url_the_provider_no_longer_has_is_refused() -> None:
    provider = make_provider(region=Region.UNKNOWN, base_url=OTHER_PUBLIC_URL)

    with pytest.raises(DeclaredEndpointChangedError):
        services.attest_region(None, provider, Region.EU, base_url=PUBLIC_URL)

    provider.refresh_from_db()
    assert provider.region == Region.UNKNOWN


@pytest.mark.django_db
def test_activating_a_profile_deactivates_the_other_of_its_role_only() -> None:
    staff = make_user(is_staff=True)
    provider = make_provider()
    first = make_model_profile(provider, ModelRole.EMBED)
    second = make_model_profile(provider, ModelRole.EMBED)
    reranker = make_model_profile(
        make_provider(adapter_kind=AdapterKind.TEI_RERANK), ModelRole.RERANK
    )
    services.activate_profile(staff, first)
    services.activate_profile(staff, reranker)

    services.activate_profile(staff, second)

    active = set(ModelProfile.objects.filter(is_active=True).values_list("pk", flat=True))
    assert active == {second.pk, reranker.pk}
    event = AuditEvent.objects.filter(action=actions.MODEL_PROFILE_ACTIVATED).last()
    assert event is not None
    assert event.data["previous_profile"] == str(first.public_id)


@pytest.mark.django_db
def test_activating_the_active_profile_again_records_nothing_new() -> None:
    profile = make_model_profile(make_provider())
    services.activate_profile(None, profile)

    services.activate_profile(None, profile)

    assert AuditEvent.objects.filter(action=actions.MODEL_PROFILE_ACTIVATED).count() == 1


@pytest.mark.parametrize("region", [Region.NON_EU, Region.UNKNOWN])
@pytest.mark.django_db
def test_under_eu_only_a_profile_of_a_provider_outside_the_eu_cannot_be_activated(
    settings: Settings, region: Region
) -> None:
    settings.KANON_AI_RESIDENCY = "eu_only"
    profile = make_model_profile(make_provider(region=region))

    with pytest.raises(ResidencyViolationError):
        services.activate_profile(make_user(is_staff=True), profile)

    profile.refresh_from_db()
    assert not profile.is_active
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_under_any_a_profile_of_a_non_eu_provider_can_be_activated(
    settings: Settings,
) -> None:
    settings.KANON_AI_RESIDENCY = "any"
    profile = make_model_profile(make_provider(region=Region.NON_EU))

    assert services.activate_profile(None, profile).is_active


@pytest.mark.django_db
def test_a_profile_of_a_disabled_provider_cannot_be_activated() -> None:
    profile = make_model_profile(make_provider(is_enabled=False))

    with pytest.raises(ProviderDisabledError):
        services.activate_profile(None, profile)


@pytest.mark.django_db
def test_non_staff_can_change_nothing() -> None:
    member = make_user()
    provider = make_provider()
    profile = make_model_profile(provider)

    with pytest.raises(StaffRequiredError):
        services.create_provider(member, LOCAL_DETAILS, region=Region.LOCAL, api_key=None)
    with pytest.raises(StaffRequiredError):
        services.update_provider(member, provider, ProviderDetails.of(provider))
    with pytest.raises(StaffRequiredError):
        services.attest_region(member, provider, Region.EU, base_url=provider.base_url)
    with pytest.raises(StaffRequiredError):
        services.activate_profile(member, profile)
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_inactive_staff_are_refused() -> None:
    with pytest.raises(StaffRequiredError):
        services.activate_profile(
            make_user(is_staff=True, is_active=False), make_model_profile(make_provider())
        )


@pytest.mark.django_db
def test_staff_create_an_inactive_profile_and_the_event_records_its_settings() -> None:
    staff = make_user(is_staff=True)
    provider = make_provider()

    profile = services.create_profile(
        staff,
        ProfileDetails(
            provider=provider,
            role=ModelRole.EMBED,
            model_name="e5-test",
            max_batch=32,
            max_input_chars=2000,
            query_prefix="query: ",
            passage_prefix="passage: ",
        ),
    )

    assert (profile.is_active, profile.dimensions, profile.provider) == (False, None, provider)
    event = AuditEvent.objects.get(action=actions.MODEL_PROFILE_CREATED)
    assert (event.actor, event.target_id) == (staff, str(profile.pk))
    assert (event.data["model_name"], event.data["query_prefix"]) == ("e5-test", "query: ")


@pytest.mark.django_db
def test_only_staff_create_a_profile() -> None:
    details = ProfileDetails(make_provider(), ModelRole.CHAT, "chat-test", 1, 1000)

    with pytest.raises(StaffRequiredError):
        services.create_profile(make_user(), details)

    assert not ModelProfile.objects.exists()


@pytest.mark.django_db
def test_an_embed_profile_no_connection_test_measured_cannot_be_activated() -> None:
    profile = make_model_profile(make_provider(), ModelRole.EMBED, dimensions=None)

    with pytest.raises(ConnectionTestRequiredError):
        services.activate_profile(make_user(is_staff=True), profile)

    profile.refresh_from_db()
    assert not profile.is_active


@pytest.mark.django_db
def test_a_rerank_profile_needs_no_connection_test_to_be_activated() -> None:
    profile = make_model_profile(
        make_provider(adapter_kind=AdapterKind.TEI_RERANK), ModelRole.RERANK
    )

    assert services.activate_profile(make_user(is_staff=True), profile).is_active


@pytest.mark.django_db
def test_deactivating_a_profile_leaves_its_role_without_one_and_is_audited() -> None:
    staff = make_user(is_staff=True)
    profile = services.activate_profile(staff, make_model_profile(make_provider()))

    services.deactivate_profile(staff, profile)

    assert not ModelProfile.objects.filter(is_active=True).exists()
    event = AuditEvent.objects.get(action=actions.MODEL_PROFILE_DEACTIVATED)
    assert (event.actor, event.data["role"]) == (staff, ModelRole.EMBED)


@pytest.mark.django_db
def test_deactivating_an_inactive_profile_records_nothing() -> None:
    profile = make_model_profile(make_provider())

    services.deactivate_profile(None, profile)

    assert not AuditEvent.objects.filter(action=actions.MODEL_PROFILE_DEACTIVATED).exists()


@pytest.mark.django_db
def test_only_staff_deactivate_a_profile() -> None:
    profile = services.activate_profile(None, make_model_profile(make_provider()))

    with pytest.raises(StaffRequiredError):
        services.deactivate_profile(make_user(), profile)

    profile.refresh_from_db()
    assert profile.is_active


@pytest.mark.django_db
def test_create_profile_refuses_a_role_its_provider_adapter_kind_cannot_serve() -> None:
    provider = make_provider(adapter_kind=AdapterKind.OPENAI_COMPATIBLE)
    details = ProfileDetails(provider, ModelRole.RERANK, "rerank-test", 8, 1000)

    with pytest.raises(AdapterKindUnsupportedError):
        services.create_profile(make_user(is_staff=True), details)

    assert not ModelProfile.objects.exists()


@pytest.mark.django_db
def test_activate_profile_refuses_a_role_its_provider_adapter_kind_cannot_serve() -> None:
    profile = make_model_profile(make_provider(adapter_kind=AdapterKind.TEI_RERANK), ModelRole.CHAT)

    with pytest.raises(AdapterKindUnsupportedError):
        services.activate_profile(make_user(is_staff=True), profile)

    profile.refresh_from_db()
    assert not profile.is_active


@pytest.mark.django_db
def test_update_provider_refuses_an_adapter_kind_its_profiles_cannot_use() -> None:
    provider = make_provider(region=Region.LOCAL, base_url="http://127.0.0.1:8080/v1")
    make_model_profile(provider, ModelRole.EMBED)
    rerank_only = dataclasses.replace(
        ProviderDetails.of(provider), adapter_kind=AdapterKind.TEI_RERANK
    )

    with pytest.raises(AdapterKindUnsupportedError, match="embed"):
        services.update_provider(make_user(is_staff=True), provider, rerank_only)

    provider.refresh_from_db()
    assert provider.adapter_kind == AdapterKind.OPENAI_COMPATIBLE


def active_local_embed_profile() -> ModelProfile:
    provider = make_provider(region=Region.LOCAL, base_url="http://127.0.0.1:8080/v1")
    return services.activate_profile(None, make_model_profile(provider, ModelRole.EMBED))


def move(actor: User, provider: Provider) -> Provider:
    moved = dataclasses.replace(ProviderDetails.of(provider), base_url=MOVED_LOCAL_URL)
    return services.update_provider(actor, provider, moved, declared_region=Region.LOCAL)


@pytest.mark.django_db
def test_moving_a_provider_retires_its_profiles_and_takes_the_active_one_out_of_service() -> None:
    profile = active_local_embed_profile()
    inactive = make_model_profile(profile.provider, ModelRole.CHAT)

    move(make_user(is_staff=True), profile.provider)

    profile.refresh_from_db()
    assert (profile.is_active, profile.dimensions, profile.endpoint_changed) == (False, None, True)
    inactive.refresh_from_db()
    assert inactive.endpoint_changed
    assert AuditEvent.objects.filter(action=actions.MODEL_PROFILE_DEACTIVATED).count() == 1
    event = AuditEvent.objects.get(action=actions.PROVIDER_UPDATED)
    assert sorted(event.data["profiles_retired"]) == sorted(
        [str(profile.public_id), str(inactive.public_id)]
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda details: dataclasses.replace(details, base_url=MOVED_LOCAL_URL),
        lambda details: dataclasses.replace(
            details, adapter_kind=AdapterKind.COHERE_COMPATIBLE_RERANK
        ),
    ],
)
@pytest.mark.django_db
def test_a_profile_whose_provider_endpoint_changed_cannot_be_activated_again(
    change: Callable[[ProviderDetails], ProviderDetails],
) -> None:
    staff = make_user(is_staff=True)
    provider = make_provider(
        Region.LOCAL, adapter_kind=AdapterKind.TEI_RERANK, base_url="http://127.0.0.1:8080/v1"
    )
    profile = services.activate_profile(staff, make_model_profile(provider, ModelRole.RERANK))

    services.update_provider(
        staff, provider, change(ProviderDetails.of(provider)), declared_region=Region.LOCAL
    )

    with pytest.raises(ProfileEndpointChangedError):
        services.activate_profile(staff, profile)
    profile.refresh_from_db()
    assert not profile.is_active


@pytest.mark.django_db
def test_a_new_profile_serves_a_moved_provider() -> None:
    staff = make_user(is_staff=True)
    profile = active_local_embed_profile()
    move(staff, profile.provider)

    replacement = make_model_profile(profile.provider, ModelRole.EMBED)

    assert services.activate_profile(staff, replacement).is_active
    assert replacement.public_id != profile.public_id


@pytest.mark.django_db
def test_the_database_refuses_an_active_retired_profile() -> None:
    profile = make_model_profile(make_provider(), endpoint_changed=True)

    with pytest.raises(IntegrityError):
        ModelProfile.objects.filter(pk=profile.pk).update(is_active=True)


@pytest.mark.parametrize("origin", [Origin.WEB, Origin.API, Origin.WORKER])
@pytest.mark.django_db
def test_an_actorless_call_from_any_origin_but_the_command_line_is_refused(
    origin: Origin,
) -> None:
    provider = make_provider()
    profile = make_model_profile(provider)

    with declared_origin(origin):
        with pytest.raises(StaffRequiredError):
            services.create_provider(None, LOCAL_DETAILS, region=Region.LOCAL, api_key=None)
        with pytest.raises(StaffRequiredError):
            services.update_provider(None, provider, ProviderDetails.of(provider))
        with pytest.raises(StaffRequiredError):
            services.activate_profile(None, profile)
    assert not AuditEvent.objects.exists()


@pytest.mark.django_db
def test_an_actorless_call_from_the_command_line_is_the_operator() -> None:
    with declared_origin(Origin.CLI):
        provider = services.create_provider(None, LOCAL_DETAILS, region=Region.LOCAL, api_key=None)

    assert Provider.objects.filter(pk=provider.pk).exists()


@pytest.mark.parametrize(
    "change",
    [
        lambda details: dataclasses.replace(details, name="Renamed"),
        lambda details: dataclasses.replace(details, is_enabled=False),
    ],
)
@pytest.mark.django_db
def test_renaming_or_disabling_a_provider_keeps_its_active_profile(
    change: Callable[[ProviderDetails], ProviderDetails],
) -> None:
    profile = active_local_embed_profile()
    changed = change(ProviderDetails.of(profile.provider))

    services.update_provider(make_user(is_staff=True), profile.provider, changed)

    profile.refresh_from_db()
    assert (profile.is_active, profile.dimensions) == (True, 384)


@pytest.mark.django_db
def test_an_eu_provider_moved_without_a_declaration_gets_no_activation_and_no_call(
    settings: Settings,
) -> None:
    """Refused, the move leaves the declared endpoint in place; declared `non_eu`, the new
    endpoint is refused by the policy at activation and at a call."""
    settings.KANON_AI_RESIDENCY = "eu_only"
    declarer, mover = make_user(is_staff=True), make_user(is_staff=True)
    details = dataclasses.replace(LOCAL_DETAILS, base_url=PUBLIC_URL)
    provider = services.create_provider(declarer, details, region=Region.EU, api_key=None)
    moved = dataclasses.replace(details, base_url=OTHER_PUBLIC_URL)

    with pytest.raises(RegionDeclarationRequiredError):
        services.update_provider(mover, provider, moved)

    provider.refresh_from_db()
    assert (provider.base_url, provider.region_attested_by) == (PUBLIC_URL, declarer)

    services.update_provider(mover, provider, moved, declared_region=Region.NON_EU)
    profile = make_model_profile(provider, ModelRole.EMBED)
    with pytest.raises(ResidencyViolationError):
        services.activate_profile(mover, profile)
    ModelProfile.objects.filter(pk=profile.pk).update(is_active=True)
    with respx.mock() as router, pytest.raises(ResidencyViolationError):
        gateway.embed_passages(EmbedProfileIdentity.of(profile), ["text"])
    assert not router.calls


@pytest.mark.django_db
def test_a_moved_provider_s_region_is_attested_by_whoever_moved_it() -> None:
    declarer, mover = make_user(is_staff=True), make_user(is_staff=True)
    provider = services.create_provider(declarer, LOCAL_DETAILS, region=Region.LOCAL, api_key=None)
    declared_at = provider.region_attested_at
    assert declared_at is not None

    move(mover, provider)

    provider.refresh_from_db()
    assert (provider.base_url, provider.region_attested_by) == (MOVED_LOCAL_URL, mover)
    assert provider.region_attested_at is not None
    assert provider.region_attested_at > declared_at
    event = AuditEvent.objects.get(action=actions.PROVIDER_REGION_ATTESTED)
    assert event.actor == mover


def authorization_of_a_call_to(provider: Provider) -> str | None:
    """The Authorization header of a call to the provider's present base URL."""
    profile = make_model_profile(provider, ModelRole.EMBED, dimensions=1)
    services.activate_profile(None, profile)
    reply = httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})
    with respx.mock() as router:
        route = router.post(provider.base_url + "/embeddings").mock(return_value=reply)
        gateway.embed_passages(EmbedProfileIdentity.of(profile), ["text"])
    header: str | None = route.calls.last.request.headers.get("authorization")
    return header


@pytest.mark.parametrize(
    ("new_key", "sent"), [(None, None), ("sk-new-test-only", "Bearer sk-new-test-only")]
)
@pytest.mark.django_db
def test_a_moved_provider_is_never_sent_the_key_of_its_old_endpoint(
    settings: Settings, new_key: str | None, sent: str | None
) -> None:
    use_fernet_key(settings)
    provider = services.create_provider(None, LOCAL_DETAILS, region=Region.LOCAL, api_key=API_KEY)
    moved = dataclasses.replace(LOCAL_DETAILS, base_url=MOVED_LOCAL_URL)

    provider = services.update_provider(
        None, provider, moved, new_api_key=new_key, declared_region=Region.LOCAL
    )

    assert authorization_of_a_call_to(provider) == sent
    event = AuditEvent.objects.get(action=actions.PROVIDER_UPDATED)
    assert event.data["api_key_removed"] is (new_key is None)
    assert event.data["api_key_replaced"] is (new_key is not None)


@pytest.mark.parametrize("change", [{"name": "Renamed"}, {"is_enabled": False}])
@pytest.mark.django_db
def test_a_change_of_name_or_of_the_enabled_flag_keeps_the_key_and_the_declaration(
    settings: Settings, change: dict[str, Any]
) -> None:
    use_fernet_key(settings)
    declarer = make_user(is_staff=True)
    provider = services.create_provider(
        declarer, LOCAL_DETAILS, region=Region.LOCAL, api_key=API_KEY
    )

    updated = services.update_provider(
        make_user(is_staff=True), provider, dataclasses.replace(LOCAL_DETAILS, **change)
    )

    assert reveal_api_key(updated) == API_KEY
    assert updated.region_attested_by == declarer
