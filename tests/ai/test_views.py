"""The staff pages for model providers and profiles, through HTTP. Providers are faked with
respx; no test touches a network."""

import json
import re

import httpx
import pytest
import respx
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from pytest_django.fixtures import Settings

from kanon.accounts.models import User
from kanon.accounts.permissions import Role
from kanon.ai import services
from kanon.ai.models import AdapterKind, ModelProfile, ModelRole, Provider
from kanon.ai.residency import Region
from kanon.ai.secrets import reveal_api_key
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from tests.factories import (
    make_member,
    make_model_profile,
    make_organisation,
    make_provider,
    make_user,
    use_fernet_key,
)

pytestmark = pytest.mark.django_db

API_KEY = "sk-test-only-not-a-real-key"
LOCAL_BASE_URL = "http://127.0.0.1:8080/v1"
EMBEDDINGS = LOCAL_BASE_URL + "/embeddings"
# An IP literal, so that the URL check asks no resolver.
PUBLIC_BASE_URL = "https://93.184.215.14/v1"
MOVED_BASE_URL = "https://93.184.215.15/v1"

PAGES = ("ai:status", "ai:providers", "ai:add-provider", "ai:profiles", "ai:add-profile")
PROVIDER_PAGES = ("ai:edit-provider", "ai:attest-region")
PROVIDER_ACTIONS = ("ai:enable-provider", "ai:disable-provider")
PROFILE_ACTIONS = ("ai:test-connection", "ai:activate-profile", "ai:deactivate-profile")


def logged_in_staff(client: Client) -> User:
    user = make_user(is_staff=True)
    client.force_login(user)
    return user


def every_url(provider: Provider, profile: ModelProfile) -> list[tuple[str, str]]:
    """(method, url) for every staff page and action."""
    return (
        [("get", reverse(name)) for name in PAGES]
        + [("post", reverse(name)) for name in ("ai:add-provider", "ai:add-profile")]
        + [("get", reverse(name, args=[provider.public_id])) for name in PROVIDER_PAGES]
        + [("post", reverse(name, args=[provider.public_id])) for name in PROVIDER_PAGES]
        + [("post", reverse(name, args=[provider.public_id])) for name in PROVIDER_ACTIONS]
        + [("post", reverse(name, args=[profile.public_id])) for name in PROFILE_ACTIONS]
    )


def page_text(client: Client, url: str) -> str:
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def embeddings_reply(request: httpx.Request) -> httpx.Response:
    """An embeddings endpoint answering 384-dimension vectors, like the bundled container."""
    inputs = json.loads(request.content)["input"]
    data = [{"index": index, "embedding": [0.1] * 384} for index in range(len(inputs))]
    return httpx.Response(200, json={"data": data})


def test_a_member_who_is_not_staff_gets_403_on_every_page_and_action(client: Client) -> None:
    provider = make_provider(Region.LOCAL, base_url=LOCAL_BASE_URL, is_enabled=False)
    profile = make_model_profile(provider)
    client.force_login(make_member(make_organisation(), Role.OWNER))

    statuses = {
        url: getattr(client, method)(url).status_code
        for method, url in every_url(provider, profile)
    }

    assert set(statuses.values()) == {403}
    provider.refresh_from_db()
    profile.refresh_from_db()
    assert (provider.is_enabled, profile.is_active) == (False, False)


def test_a_visitor_is_sent_to_log_in(client: Client) -> None:
    response = client.get(reverse("ai:status"))

    assert response.status_code == 302
    assert response["Location"].startswith(reverse("accounts:login"))


def test_staff_reach_every_page(client: Client) -> None:
    logged_in_staff(client)
    provider = make_provider()

    for url in [reverse(name) for name in PAGES] + [
        reverse(name, args=[provider.public_id]) for name in PROVIDER_PAGES
    ]:
        page_text(client, url)


def test_the_status_panel_shows_the_active_profile_of_each_role_and_the_policy(
    client: Client,
) -> None:
    logged_in_staff(client)
    profile = make_model_profile(make_provider(), ModelRole.EMBED, model_name="e5-test")
    services.activate_profile(None, profile)

    text = page_text(client, reverse("ai:status"))

    assert "e5-test" in text
    assert "<code>eu_only</code>" in text
    assert text.count("None active") == 2


def test_the_api_key_is_never_shown_on_the_edit_page(client: Client, settings: Settings) -> None:
    use_fernet_key(settings)
    staff = logged_in_staff(client)
    provider = services.create_provider(
        staff,
        services.ProviderDetails("Hosted", AdapterKind.OPENAI_COMPATIBLE, PUBLIC_BASE_URL),
        region=Region.EU,
        api_key=API_KEY,
    )

    text = page_text(client, reverse("ai:edit-provider", args=[provider.public_id]))

    assert API_KEY not in text
    assert re.search(r'<input type="password" name="api_key"[^>]*>', text)
    assert 'name="api_key" value' not in text


def test_a_refused_provider_form_does_not_echo_the_api_key(client: Client) -> None:
    logged_in_staff(client)

    response = client.post(
        reverse("ai:add-provider"),
        {
            "name": "Plain http in the EU",
            "adapter_kind": AdapterKind.OPENAI_COMPATIBLE,
            "base_url": "http://models.example.org/v1",
            "region": Region.EU,
            "declaration": "on",
            "api_key": API_KEY,
        },
    )

    text = response.content.decode()
    assert response.status_code == 200
    assert "https" in text
    assert API_KEY not in text
    assert not Provider.objects.exists()


def test_adding_a_provider_records_the_staff_member_as_declaring_its_region(
    client: Client,
) -> None:
    staff = logged_in_staff(client)

    client.post(
        reverse("ai:add-provider"),
        {
            "name": "Local inference",
            "adapter_kind": AdapterKind.OPENAI_COMPATIBLE,
            "base_url": LOCAL_BASE_URL,
            "region": Region.LOCAL,
            "declaration": "on",
        },
    )

    provider = Provider.objects.get()
    assert (provider.region, provider.region_attested_by) == (Region.LOCAL, staff)


def test_a_provider_is_not_added_without_the_region_declaration(client: Client) -> None:
    logged_in_staff(client)

    client.post(
        reverse("ai:add-provider"),
        {
            "name": "Local inference",
            "adapter_kind": AdapterKind.OPENAI_COMPATIBLE,
            "base_url": LOCAL_BASE_URL,
            "region": Region.LOCAL,
        },
    )

    assert not Provider.objects.exists()


def test_the_region_page_says_the_region_is_the_operators_declaration(client: Client) -> None:
    logged_in_staff(client)
    provider = make_provider()

    text = page_text(client, reverse("ai:attest-region", args=[provider.public_id]))

    assert "Kanon cannot check where an endpoint is hosted" in text
    assert "the operator is responsible for it" in text


def test_declaring_a_region_records_who_declared_it(client: Client) -> None:
    staff = logged_in_staff(client)
    provider = make_provider(Region.EU, base_url=PUBLIC_BASE_URL)

    client.post(
        reverse("ai:attest-region", args=[provider.public_id]),
        {"region": Region.NON_EU, "declaration": "on", "base_url": PUBLIC_BASE_URL},
    )

    provider.refresh_from_db()
    assert (provider.region, provider.region_attested_by) == (Region.NON_EU, staff)


def test_editing_a_provider_keeps_its_key_when_the_key_field_is_left_empty(
    client: Client, settings: Settings
) -> None:
    use_fernet_key(settings)
    staff = logged_in_staff(client)
    provider = services.create_provider(
        staff,
        services.ProviderDetails("Hosted", AdapterKind.OPENAI_COMPATIBLE, PUBLIC_BASE_URL),
        region=Region.EU,
        api_key=API_KEY,
    )
    stored_key = Provider.objects.get().api_key_encrypted

    client.post(
        reverse("ai:edit-provider", args=[provider.public_id]),
        {
            "name": "Renamed",
            "adapter_kind": AdapterKind.OPENAI_COMPATIBLE,
            "base_url": PUBLIC_BASE_URL,
            "api_key": "",
        },
    )

    provider.refresh_from_db()
    assert (provider.name, provider.api_key_encrypted) == ("Renamed", stored_key)


def test_staff_enable_and_disable_a_provider(client: Client) -> None:
    logged_in_staff(client)
    provider = make_provider(Region.LOCAL, base_url=LOCAL_BASE_URL, is_enabled=False)

    client.post(reverse("ai:enable-provider", args=[provider.public_id]))
    provider.refresh_from_db()
    enabled = provider.is_enabled
    client.post(reverse("ai:disable-provider", args=[provider.public_id]))
    provider.refresh_from_db()

    assert (enabled, provider.is_enabled) == (True, False)


def test_adding_a_profile_keeps_the_trailing_space_of_its_prefixes(client: Client) -> None:
    logged_in_staff(client)
    provider = make_provider()

    client.post(
        reverse("ai:add-profile"),
        {
            "provider": provider.public_id,
            "role": ModelRole.EMBED,
            "model_name": "intfloat/multilingual-e5-small",
            "query_prefix": "query: ",
            "passage_prefix": "passage: ",
            "max_batch": 32,
            "max_input_chars": 2000,
        },
    )

    profile = ModelProfile.objects.get()
    assert (profile.query_prefix, profile.passage_prefix) == ("query: ", "passage: ")
    assert (profile.dimensions, profile.is_active) == (None, False)


def test_activating_an_embed_profile_without_a_passing_test_is_refused(client: Client) -> None:
    logged_in_staff(client)
    profile = make_model_profile(make_provider(), ModelRole.EMBED, dimensions=None)

    response = client.post(reverse("ai:activate-profile", args=[profile.public_id]), follow=True)

    profile.refresh_from_db()
    assert not profile.is_active
    assert "Run a connection test" in response.content.decode()


def test_a_retired_profile_is_shown_retired_and_its_activation_refused(client: Client) -> None:
    logged_in_staff(client)
    profile = make_model_profile(make_provider(), ModelRole.EMBED, endpoint_changed=True)
    activate_url = reverse("ai:activate-profile", args=[profile.public_id])

    text = page_text(client, reverse("ai:profiles"))
    response = client.post(activate_url, follow=True)

    assert "Retired: its provider's endpoint changed" in text
    assert activate_url not in text
    assert "Add a new profile for the new endpoint" in response.content.decode()
    profile.refresh_from_db()
    assert not profile.is_active


def test_bootstrap_then_test_connection_measures_the_dimensions_and_allows_activation(
    client: Client,
) -> None:
    call_command("bootstrap_local_inference", base_url=LOCAL_BASE_URL, stdout=None)
    logged_in_staff(client)
    profile = ModelProfile.objects.get()

    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(side_effect=embeddings_reply)
        tested = client.post(reverse("ai:test-connection", args=[profile.public_id]), follow=True)
    client.post(reverse("ai:activate-profile", args=[profile.public_id]))

    profile.refresh_from_db()
    assert "It returns 384 dimensions." in tested.content.decode()
    assert (profile.dimensions, profile.is_active) == (384, True)
    sent = json.loads(route.calls.last.request.content)["input"]
    assert all(text.startswith("passage: ") for text in sent)


def test_a_failed_connection_test_shows_the_providers_error_without_the_key(
    client: Client, settings: Settings
) -> None:
    use_fernet_key(settings)
    staff = logged_in_staff(client)
    provider = services.create_provider(
        staff,
        services.ProviderDetails(
            "Local with a key", AdapterKind.OPENAI_COMPATIBLE, LOCAL_BASE_URL, is_enabled=True
        ),
        region=Region.LOCAL,
        api_key=API_KEY,
    )
    profile = make_model_profile(provider, ModelRole.EMBED, dimensions=None)

    with respx.mock() as router:
        router.post(EMBEDDINGS).mock(return_value=httpx.Response(401, text=API_KEY))
        response = client.post(reverse("ai:test-connection", args=[profile.public_id]), follow=True)

    text = response.content.decode()
    assert "did not succeed" in text
    assert "Local with a key" in text
    assert "HTTP 401" in text
    assert API_KEY not in text
    event = AuditEvent.objects.get(action=actions.MODEL_PROFILE_CONNECTION_TESTED)
    assert event.data["succeeded"] is False
    assert API_KEY not in str(event.data)
    profile.refresh_from_db()
    assert profile.dimensions is None


def test_staff_deactivate_a_profile(client: Client) -> None:
    logged_in_staff(client)
    profile = services.activate_profile(None, make_model_profile(make_provider()))

    client.post(reverse("ai:deactivate-profile", args=[profile.public_id]))

    profile.refresh_from_db()
    assert not profile.is_active


def test_another_providers_page_for_an_unknown_identifier_is_404(client: Client) -> None:
    logged_in_staff(client)

    response = client.get(
        reverse("ai:edit-provider", args=["00000000-0000-0000-0000-000000000000"])
    )

    assert response.status_code == 404


def hosted_provider(staff: User, settings: Settings) -> Provider:
    use_fernet_key(settings)
    return services.create_provider(
        staff,
        services.ProviderDetails("Hosted", AdapterKind.OPENAI_COMPATIBLE, PUBLIC_BASE_URL),
        region=Region.EU,
        api_key=API_KEY,
    )


def post_edit(client: Client, provider: Provider, **fields: str) -> str:
    """The page shown after the edit form is sent, with the provider's details unless given."""
    data = {"name": provider.name, "adapter_kind": provider.adapter_kind}
    response = client.post(
        reverse("ai:edit-provider", args=[provider.public_id]),
        data | {"base_url": provider.base_url} | fields,
        follow=True,
    )
    return response.content.decode()


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({}, "its region must be declared again"),
        ({"region": Region.EU}, "both choose it and tick the declaration"),
        ({"declaration": "on"}, "both choose it and tick the declaration"),
    ],
)
def test_the_edit_page_refuses_a_new_base_url_without_a_whole_region_declaration(
    client: Client, settings: Settings, fields: dict[str, str], reason: str
) -> None:
    provider = hosted_provider(logged_in_staff(client), settings)

    text = post_edit(client, provider, base_url=MOVED_BASE_URL, **fields)

    assert reason in text
    provider.refresh_from_db()
    assert provider.base_url == PUBLIC_BASE_URL


@pytest.mark.parametrize(
    ("api_key", "said"),
    [
        ("", "it now has no stored API key"),
        ("sk-new-test-only", "the API key you entered is stored for it"),
    ],
)
def test_the_edit_page_says_what_became_of_the_key_when_the_base_url_changed(
    client: Client, settings: Settings, api_key: str, said: str
) -> None:
    provider = hosted_provider(logged_in_staff(client), settings)

    text = post_edit(
        client,
        provider,
        base_url=MOVED_BASE_URL,
        region=Region.EU,
        declaration="on",
        api_key=api_key,
    )

    assert said in text
    provider.refresh_from_db()
    assert provider.base_url == MOVED_BASE_URL
    assert reveal_api_key(provider) == (api_key or None)


def test_the_region_page_refuses_a_declaration_made_for_a_base_url_since_changed(
    client: Client,
) -> None:
    logged_in_staff(client)
    provider = make_provider(Region.UNKNOWN, base_url=PUBLIC_BASE_URL)
    url = reverse("ai:attest-region", args=[provider.public_id])
    shown = re.search(r'name="base_url" value="([^"]+)"', page_text(client, url))
    assert shown is not None
    Provider.objects.filter(pk=provider.pk).update(base_url=MOVED_BASE_URL)

    response = client.post(
        url, {"region": Region.EU, "declaration": "on", "base_url": shown.group(1)}
    )

    assert "changed since this page was opened" in response.content.decode()
    provider.refresh_from_db()
    assert provider.region == Region.UNKNOWN


def test_a_refused_connection_test_says_the_profile_is_as_it_was(client: Client) -> None:
    logged_in_staff(client)
    provider = make_provider(Region.LOCAL, base_url=LOCAL_BASE_URL, is_enabled=False)
    profile = make_model_profile(provider)

    response = client.post(reverse("ai:test-connection", args=[profile.public_id]), follow=True)

    text = response.content.decode()
    assert "was refused before any call, and the profile is as it was" in text
    assert "is disabled" in text


@pytest.mark.parametrize(
    ("role", "max_batch", "profiles", "said"),
    [
        (ModelRole.CHAT, "", 1, "Added model profile"),
        (ModelRole.CHAT, "8", 0, "the chat role has no batches"),
        (ModelRole.EMBED, "", 0, "Enter the largest batch for this role"),
    ],
)
def test_the_profile_form_asks_every_role_but_chat_for_a_batch_size(
    client: Client, role: ModelRole, max_batch: str, profiles: int, said: str
) -> None:
    logged_in_staff(client)

    response = client.post(
        reverse("ai:add-profile"),
        {
            "provider": make_provider().public_id,
            "role": role,
            "model_name": "model-test",
            "max_batch": max_batch,
            "max_input_chars": 2000,
        },
        follow=True,
    )

    assert said in response.content.decode()
    assert ModelProfile.objects.count() == profiles
