"""The connection test of a model profile, through its service: what each role's test measures,
what it records, and what it refuses. Models are the fakes of `kanon.ai.testing`, or respx."""

import dataclasses

import httpx
import pytest
import respx
from pytest_django.fixtures import Settings

from kanon.ai import services
from kanon.ai.errors import (
    ConnectionTestRequiredError,
    ProfileEndpointChangedError,
    StaffRequiredError,
)
from kanon.ai.gateway.probe import CHAT_USER, EMBED_TEXTS
from kanon.ai.models import AdapterKind, ModelProfile, ModelRole, Provider
from kanon.ai.residency import Region
from kanon.ai.services import ProviderDetails
from kanon.ai.services_test_connection import CHAT_REPLY_SHOWN_CHARS, run_connection_test
from kanon.ai.testing import use_fake_models
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.audit.origins import Origin, declared_origin
from tests.factories import make_model_profile, make_provider, make_user

pytestmark = pytest.mark.django_db

LOCAL_BASE_URL = "http://127.0.0.1:8080/v1"
# gunicorn's default worker timeout: a request still running then is killed.
WORKER_TIMEOUT_SECONDS = 30


def fake_profile(role: ModelRole) -> ModelProfile:
    return ModelProfile.objects.get(role=role, is_active=True)


def untested_embed_profile(**fields: object) -> ModelProfile:
    provider = make_provider(Region.LOCAL, base_url=LOCAL_BASE_URL)
    return make_model_profile(provider, ModelRole.EMBED, **({"dimensions": None} | fields))


def test_an_embed_test_records_the_dimensions_it_measured() -> None:
    profile = untested_embed_profile()
    reply = {"data": [{"index": i, "embedding": [0.5] * 8} for i in range(len(EMBED_TEXTS))]}

    with respx.mock() as router:
        router.post(LOCAL_BASE_URL + "/embeddings").mock(
            return_value=httpx.Response(200, json=reply)
        )
        result = run_connection_test(make_user(is_staff=True), profile)

    profile.refresh_from_db()
    assert (result.succeeded, result.dimensions, profile.dimensions) == (True, 8, 8)


def test_an_embed_test_measuring_other_dimensions_than_recorded_fails_and_clears_them() -> None:
    profile = untested_embed_profile(dimensions=384)
    reply = {"data": [{"index": i, "embedding": [0.5] * 8} for i in range(len(EMBED_TEXTS))]}

    with respx.mock() as router:
        router.post(LOCAL_BASE_URL + "/embeddings").mock(
            return_value=httpx.Response(200, json=reply)
        )
        result = run_connection_test(make_user(is_staff=True), profile)

    profile.refresh_from_db()
    assert not result.succeeded
    assert "8 dimensions where 384 were expected" in result.error
    assert profile.dimensions is None


def test_a_rerank_test_scores_the_fixed_pair() -> None:
    with use_fake_models() as fakes:
        fakes.reranker.default = 0.75
        result = run_connection_test(None, fake_profile(ModelRole.RERANK))

    assert (result.succeeded, result.score) == (True, 0.75)


def test_a_chat_test_shows_the_start_of_the_reply_and_records_none_of_it() -> None:
    with use_fake_models():
        result = run_connection_test(None, fake_profile(ModelRole.CHAT))

    assert result.succeeded
    assert result.reply == CHAT_USER[:CHAT_REPLY_SHOWN_CHARS]
    event = AuditEvent.objects.get(action=actions.MODEL_PROFILE_CONNECTION_TESTED)
    assert CHAT_USER not in str(event.data)


def test_every_test_is_audited_with_its_outcome_and_duration() -> None:
    actor = make_user(is_staff=True)
    with use_fake_models():
        profile = fake_profile(ModelRole.EMBED)
        run_connection_test(actor, profile)

    event = AuditEvent.objects.get(action=actions.MODEL_PROFILE_CONNECTION_TESTED)
    assert (event.actor, event.target_id) == (actor, str(profile.pk))
    assert event.data["succeeded"] is True
    assert event.data["duration_ms"] >= 0
    assert all(text not in str(event.data) for text in EMBED_TEXTS)


def test_the_residency_policy_refuses_the_test_of_a_provider_outside_the_eu(
    settings: Settings,
) -> None:
    settings.KANON_AI_RESIDENCY = "eu_only"
    provider = make_provider(Region.NON_EU, adapter_kind=AdapterKind.OPENAI_COMPATIBLE)
    profile = make_model_profile(provider, ModelRole.EMBED, dimensions=None)

    with respx.mock() as router:
        result = run_connection_test(make_user(is_staff=True), profile)

    assert not result.succeeded
    assert "residency policy" in result.error
    assert not router.calls


def test_an_actorless_connection_test_from_a_request_is_refused() -> None:
    with declared_origin(Origin.WEB), pytest.raises(StaffRequiredError):
        run_connection_test(None, untested_embed_profile())


def test_only_staff_run_a_connection_test() -> None:
    with pytest.raises(StaffRequiredError):
        run_connection_test(make_user(), untested_embed_profile())

    assert not AuditEvent.objects.filter(action=actions.MODEL_PROFILE_CONNECTION_TESTED).exists()


def test_a_compressed_reply_is_a_failed_and_audited_test() -> None:
    profile = untested_embed_profile()
    gzip_reply = httpx.Response(
        200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"\x1f\x8b")
    )

    with respx.mock() as router:
        router.post(LOCAL_BASE_URL + "/embeddings").mock(return_value=gzip_reply)
        result = run_connection_test(make_user(is_staff=True), profile)

    assert not result.succeeded
    assert "compressed" in result.error
    event = AuditEvent.objects.get(action=actions.MODEL_PROFILE_CONNECTION_TESTED)
    assert event.data["succeeded"] is False


def test_a_test_against_a_hanging_endpoint_makes_one_short_attempt_and_is_audited() -> None:
    profile = untested_embed_profile()

    with respx.mock() as router:
        route = router.post(LOCAL_BASE_URL + "/embeddings").mock(
            side_effect=httpx.ReadTimeout("no answer")
        )
        result = run_connection_test(make_user(is_staff=True), profile)

    assert route.call_count == 1
    timeouts = route.calls[0].request.extensions["timeout"]
    assert timeouts["connect"] + timeouts["read"] < WORKER_TIMEOUT_SECONDS
    assert not result.succeeded
    event = AuditEvent.objects.get(action=actions.MODEL_PROFILE_CONNECTION_TESTED)
    assert event.data["succeeded"] is False


def embeddings_of_length(dimensions: int) -> httpx.Response:
    data = [{"index": i, "embedding": [0.5] * dimensions} for i in range(len(EMBED_TEXTS))]
    return httpx.Response(200, json={"data": data})


def test_an_embed_profile_whose_latest_test_failed_cannot_be_activated() -> None:
    staff = make_user(is_staff=True)
    profile = untested_embed_profile()
    with respx.mock() as router:
        router.post(LOCAL_BASE_URL + "/embeddings").mock(
            side_effect=[embeddings_of_length(8), httpx.Response(404)]
        )
        assert run_connection_test(staff, profile).succeeded
        assert not run_connection_test(staff, profile).succeeded

    with pytest.raises(ConnectionTestRequiredError):
        services.activate_profile(staff, profile)


def test_a_failed_test_takes_the_active_embed_profile_out_of_service() -> None:
    staff = make_user(is_staff=True)
    profile = untested_embed_profile()
    with respx.mock() as router:
        router.post(LOCAL_BASE_URL + "/embeddings").mock(
            side_effect=[embeddings_of_length(8), httpx.Response(404)]
        )
        run_connection_test(staff, profile)
        services.activate_profile(staff, profile)
        run_connection_test(staff, profile)

    profile.refresh_from_db()
    assert (profile.is_active, profile.dimensions) == (False, None)
    assert AuditEvent.objects.filter(action=actions.MODEL_PROFILE_DEACTIVATED).exists()


def test_an_embed_profile_whose_provider_moved_cannot_be_activated_even_after_a_new_test() -> None:
    staff = make_user(is_staff=True)
    profile = untested_embed_profile()
    moved_url = "http://127.0.0.1:8081/v1"
    with respx.mock() as router:
        router.post(LOCAL_BASE_URL + "/embeddings").mock(return_value=embeddings_of_length(8))
        router.post(moved_url + "/embeddings").mock(return_value=embeddings_of_length(8))
        run_connection_test(staff, profile)
        moved = dataclasses.replace(ProviderDetails.of(profile.provider), base_url=moved_url)
        services.update_provider(staff, profile.provider, moved, declared_region=Region.LOCAL)
        profile = ModelProfile.objects.get(pk=profile.pk)
        assert run_connection_test(staff, profile).succeeded

    with pytest.raises(ProfileEndpointChangedError, match="Add a new profile"):
        services.activate_profile(staff, profile)
    profile.refresh_from_db()
    assert not profile.is_active


def test_renaming_a_provider_keeps_its_embed_profiles_tested() -> None:
    staff = make_user(is_staff=True)
    profile = untested_embed_profile()
    with respx.mock() as router:
        router.post(LOCAL_BASE_URL + "/embeddings").mock(return_value=embeddings_of_length(8))
        run_connection_test(staff, profile)
    renamed = dataclasses.replace(ProviderDetails.of(profile.provider), name="Renamed")

    services.update_provider(staff, profile.provider, renamed)

    assert services.activate_profile(staff, profile).is_active


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"is_enabled": False}, "is disabled"),
        ({"region": Region.UNKNOWN}, "residency policy"),
        ({"region": Region.EU}, "base URL is refused"),
    ],
)
def test_a_test_refused_before_any_call_leaves_the_active_profile_as_it_was(
    settings: Settings, change: dict[str, object], reason: str
) -> None:
    settings.KANON_AI_RESIDENCY = "eu_only"
    staff = make_user(is_staff=True)
    profile = services.activate_profile(staff, untested_embed_profile(dimensions=8))
    Provider.objects.filter(pk=profile.provider_id).update(**change)

    with respx.mock() as router:
        result = run_connection_test(staff, ModelProfile.objects.get(pk=profile.pk))

    assert not router.calls
    assert (result.succeeded, result.refused) == (False, True)
    assert reason in result.error
    profile.refresh_from_db()
    assert (profile.is_active, profile.dimensions) == (True, 8)
    event = AuditEvent.objects.get(action=actions.MODEL_PROFILE_CONNECTION_TESTED)
    assert (event.data["succeeded"], event.data["refused"]) == (False, True)
