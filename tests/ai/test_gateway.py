"""The gateway: the checks it makes on every call, how it shapes embedding input, and the audit
event it writes. Providers are faked with respx; no test touches a network."""

import json
import logging
import socket
import sys

import httpx
import pytest
import respx
from cryptography.fernet import Fernet
from pytest_django.fixtures import Settings

from kanon.ai import gateway
from kanon.ai.errors import (
    AdapterKindUnsupportedError,
    AiError,
    BaseUrlRefusedError,
    ProfileNotActiveError,
    ProviderDisabledError,
    ProviderUnavailableError,
    ResidencyViolationError,
)
from kanon.ai.identity import (
    AnsweringIdentity,
    EmbedProfileIdentity,
    ModelNameSource,
    ProfileIdentity,
)
from kanon.ai.models import AdapterKind, ModelProfile, ModelRole, Provider
from kanon.ai.residency import Region
from kanon.ai.secrets import set_api_key
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.config.log import JsonFormatter
from tests.ai.expected import active, active_embed
from tests.factories import make_active_profile

pytestmark = pytest.mark.django_db

BASE_URL = "http://127.0.0.1:8001/v1"
EMBEDDINGS = BASE_URL + "/embeddings"
PUBLIC_ADDRESS = "93.184.215.14"


def embed_profile(base_url: str = BASE_URL, **fields: object) -> ModelProfile:
    return make_active_profile(ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, base_url, **fields)


def echo_lengths(request: httpx.Request) -> httpx.Response:
    """An embeddings endpoint whose vector for each input is [input length, position]."""
    inputs = json.loads(request.content)["input"]
    data = [
        {"index": index, "embedding": [float(len(text)), float(index)]}
        for index, text in enumerate(inputs)
    ]
    return httpx.Response(200, json={"data": data})


def sent_inputs(route: respx.Route) -> list[list[str]]:
    return [json.loads(call.request.content)["input"] for call in route.calls]


def resolve_to(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    def fake_getaddrinfo(_host: str, port: int, **_kwargs: object) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)


def model_call_events() -> list[AuditEvent]:
    return list(AuditEvent.objects.filter(action=actions.MODEL_CALLED).order_by("id"))


def test_switching_between_two_endpoints_is_a_configuration_change() -> None:
    first = embed_profile("http://127.0.0.1:8001/v1")
    second = embed_profile("http://127.0.0.2:8002/v1")
    reply = httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})
    with respx.mock() as router:
        first_route = router.post("http://127.0.0.1:8001/v1/embeddings").mock(return_value=reply)
        second_route = router.post("http://127.0.0.2:8002/v1/embeddings").mock(return_value=reply)
        ModelProfile.objects.filter(pk=second.pk).update(is_active=False)
        ModelProfile.objects.filter(pk=first.pk).update(is_active=True)
        gateway.embed_passages(EmbedProfileIdentity.of(first), ["text"])
        ModelProfile.objects.filter(pk=first.pk).update(is_active=False)
        ModelProfile.objects.filter(pk=second.pk).update(is_active=True)
        gateway.embed_passages(EmbedProfileIdentity.of(second), ["text"])
    assert (first_route.call_count, second_route.call_count) == (1, 1)


def test_a_provider_outside_the_eu_is_refused_at_call_time_after_the_policy_changed(
    settings: Settings,
) -> None:
    settings.KANON_AI_RESIDENCY = "any"
    profile = embed_profile()
    Provider.objects.filter(pk=profile.provider_id).update(region=Region.NON_EU)
    settings.KANON_AI_RESIDENCY = "eu_only"
    with respx.mock(assert_all_called=False) as router:
        route = router.post(EMBEDDINGS).mock(return_value=httpx.Response(500))
        with pytest.raises(ResidencyViolationError):
            gateway.embed_passages(active_embed(), ["text"])
    assert not route.called
    assert model_call_events()[-1].data["outcome"] == "refused_by_residency_policy"


def test_a_provider_disabled_after_activation_is_refused_at_call_time() -> None:
    profile = embed_profile()
    Provider.objects.filter(pk=profile.provider_id).update(is_enabled=False)
    with pytest.raises(ProviderDisabledError):
        gateway.embed_passages(active_embed(), ["text"])
    assert model_call_events()[-1].data["outcome"] == "provider_disabled"


def test_the_base_url_is_checked_again_at_call_time(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = embed_profile("https://models.example.org/v1")
    Provider.objects.filter(pk=profile.provider_id).update(region=Region.EU)
    resolve_to(monkeypatch, "10.0.0.7")
    with pytest.raises(BaseUrlRefusedError):
        gateway.embed_passages(active_embed(), ["text"])
    assert model_call_events()[-1].data["outcome"] == "base_url_refused"


def test_the_request_goes_to_the_checked_address_under_the_provider_host_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = embed_profile("https://models.example.org/v1")
    Provider.objects.filter(pk=profile.provider_id).update(region=Region.EU)
    resolve_to(monkeypatch, PUBLIC_ADDRESS)
    with respx.mock() as router:
        route = router.post(f"https://{PUBLIC_ADDRESS}/v1/embeddings").mock(
            side_effect=echo_lengths
        )
        gateway.embed_passages(active_embed(), ["text"])
    request = route.calls.last.request
    assert request.headers["host"] == "models.example.org"
    assert request.extensions["sni_hostname"] == "models.example.org"


def test_the_api_key_is_sent_as_a_bearer_token(settings: Settings) -> None:
    settings.KANON_FERNET_KEY = Fernet.generate_key().decode()
    profile = embed_profile()
    set_api_key(profile.provider, "sk-test-only")
    profile.provider.save()
    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(side_effect=echo_lengths)
        gateway.embed_passages(active_embed(), ["text"])
    assert route.calls.last.request.headers["authorization"] == "Bearer sk-test-only"


def test_queries_and_passages_get_their_own_prefixes() -> None:
    embed_profile(query_prefix="query: ", passage_prefix="passage: ")
    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(side_effect=echo_lengths)
        gateway.embed_queries(active_embed(), ["backups"])
        gateway.embed_passages(active_embed(), ["backups"])
    assert sent_inputs(route) == [["query: backups"], ["passage: backups"]]


def test_batches_are_sent_in_order_and_their_vectors_kept_in_input_order() -> None:
    embed_profile(max_batch=2)
    texts = ["a", "bb", "ccc", "dddd", "eeeee"]
    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(side_effect=echo_lengths)
        vectors = gateway.embed_passages(active_embed(), texts)
    assert sent_inputs(route) == [["a", "bb"], ["ccc", "dddd"], ["eeeee"]]
    assert [vector[0] for vector in vectors] == [1.0, 2.0, 3.0, 4.0, 5.0]


def test_inputs_are_truncated_to_the_profile_limit_and_counted() -> None:
    embed_profile(passage_prefix="p: ", max_input_chars=6)
    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(side_effect=echo_lengths)
        gateway.embed_passages(active_embed(), ["abc", "abcdef"])
    assert sent_inputs(route) == [["p: abc", "p: abc"]]
    assert model_call_events()[-1].data["truncated"] == 1


def test_one_audit_event_per_call_records_the_call_and_no_text() -> None:
    profile = embed_profile(max_batch=1)
    secret_words = ["incident-response-plan-of-the-organisation", "second-passage-text"]
    with respx.mock() as router:
        router.post(EMBEDDINGS).mock(side_effect=echo_lengths)
        gateway.embed_passages(active_embed(), secret_words)
    [event] = model_call_events()
    assert event.data == {
        "provider": str(profile.provider.public_id),
        "model_name": profile.model_name,
        "role": "embed",
        "items": 2,
        "truncated": 0,
        "duration_ms": event.data["duration_ms"],
        "outcome": "completed",
    }
    stored = json.dumps(event.data)
    assert all(word not in stored for word in secret_words)


def test_embedding_nothing_calls_no_model() -> None:
    embed_profile()
    with respx.mock():
        assert gateway.embed_passages(active_embed(), []) == []
    assert model_call_events() == []


def test_embedding_without_an_active_embed_profile_is_refused() -> None:
    expected = EmbedProfileIdentity.of(embed_profile())
    ModelProfile.objects.update(is_active=False)
    with pytest.raises(ProfileNotActiveError):
        gateway.embed_queries(expected, ["text"])


def test_without_an_active_rerank_profile_there_is_no_rerank_identity() -> None:
    assert gateway.active_identity(ModelRole.RERANK) is None


def test_reranking_no_documents_calls_no_model() -> None:
    make_active_profile(ModelRole.RERANK, AdapterKind.TEI_RERANK, BASE_URL)
    with respx.mock():
        assert gateway.rerank(active(ModelRole.RERANK), "query", []).scores == []


def score_by_text(request: httpx.Request) -> httpx.Response:
    """A TEI reranker that scores each text by the number after its first letter and, as TEI
    does, replies with the best score first."""
    texts = json.loads(request.content)["texts"]
    ranks = [{"index": index, "score": float(text[1:3])} for index, text in enumerate(texts)]
    ranks.sort(key=lambda rank: -rank["score"])
    return httpx.Response(200, json=ranks)


def test_reranking_sends_batches_of_cut_texts_and_keeps_scores_in_document_order() -> None:
    make_active_profile(
        ModelRole.RERANK, AdapterKind.TEI_RERANK, BASE_URL, max_batch=2, max_input_chars=5
    )
    documents = ["d03", "d01-long", "d05", "d02-long", "d04"]
    with respx.mock() as router:
        route = router.post(BASE_URL + "/rerank").mock(side_effect=score_by_text)
        reranking = gateway.rerank(active(ModelRole.RERANK), "a long query", documents)

    assert [json.loads(call.request.content) for call in route.calls] == [
        {"query": "a lon", "texts": ["d03", "d01-l"]},
        {"query": "a lon", "texts": ["d05", "d02-l"]},
        {"query": "a lon", "texts": ["d04"]},
    ]
    assert reranking.scores == [3.0, 1.0, 5.0, 2.0, 4.0]
    [event] = model_call_events()
    # Two documents and the query, which is counted once.
    assert (event.data["items"], event.data["truncated"]) == (5, 3)


def test_explaining_cuts_each_message_to_the_profile_limit_and_counts_the_cuts() -> None:
    make_active_profile(ModelRole.CHAT, AdapterKind.OPENAI_COMPATIBLE, BASE_URL, max_input_chars=6)
    reply = httpx.Response(200, json={"choices": [{"message": {"content": "Why."}}]})
    with respx.mock() as router:
        route = router.post(BASE_URL + "/chat/completions").mock(return_value=reply)
        gateway.explain(active(ModelRole.CHAT), "system", "user message", 10)

    messages = json.loads(route.calls.last.request.content)["messages"]
    assert [message["content"] for message in messages] == ["system", "user m"]
    assert model_call_events()[-1].data["truncated"] == 1


def test_explaining_without_an_active_chat_profile_is_refused() -> None:
    chat = make_active_profile(ModelRole.CHAT, AdapterKind.OPENAI_COMPATIBLE, BASE_URL)
    ModelProfile.objects.update(is_active=False)
    with pytest.raises(ProfileNotActiveError):
        gateway.explain(ProfileIdentity.of(chat), "system", "user", 50)


def test_an_adapter_kind_that_cannot_serve_the_role_is_refused() -> None:
    make_active_profile(ModelRole.EMBED, AdapterKind.TEI_RERANK, BASE_URL)
    with pytest.raises(AdapterKindUnsupportedError):
        gateway.embed_passages(active_embed(), ["text"])
    assert model_call_events()[-1].data["outcome"] == "refused"


def test_a_logged_gateway_error_holds_nothing_of_the_provider_reply() -> None:
    embed_profile()
    # Short enough that pydantic quotes it whole in its message, as it would a short passage.
    marker = "SECRET-PASSAGE-7f3a"
    with respx.mock() as router:
        router.post(EMBEDDINGS).mock(return_value=httpx.Response(200, text=f"no '{marker}'"))
        try:
            gateway.embed_passages(active_embed(), ["text"])
        except AiError:
            record = logging.LogRecord("kanon", logging.ERROR, __file__, 0, "failed", (), None)
            record.exc_info = sys.exc_info()
            logged = JsonFormatter().format(record)

    assert "is not in the expected format" in logged
    assert marker not in logged


def test_a_compressed_reply_makes_the_provider_unavailable() -> None:
    embed_profile()
    gzip_reply = httpx.Response(
        200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"\x1f\x8b")
    )
    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(return_value=gzip_reply)
        with pytest.raises(ProviderUnavailableError, match="compressed"):
            gateway.embed_passages(active_embed(), ["text"])

    assert route.calls.last.request.headers["accept-encoding"] == "identity"
    assert model_call_events()[-1].data["outcome"] == "provider_unavailable"


def test_a_call_expecting_a_profile_no_longer_active_is_refused_and_reaches_no_model() -> None:
    first = embed_profile("http://127.0.0.1:8001/v1")
    expected = EmbedProfileIdentity.of(first)
    with respx.mock() as router:
        route = router.post("http://127.0.0.1:8001/v1/embeddings").mock(side_effect=echo_lengths)
        gateway.embed_passages(expected, ["first batch"])
        embed_profile("http://127.0.0.2:8002/v1")
        with pytest.raises(ProfileNotActiveError):
            gateway.embed_passages(expected, ["second batch"])
    assert sent_inputs(route) == [["first batch"]]


def test_a_call_expecting_settings_the_active_profile_no_longer_has_is_refused() -> None:
    profile = embed_profile(dimensions=2)
    expected = EmbedProfileIdentity.of(profile)
    ModelProfile.objects.filter(pk=profile.pk).update(dimensions=3)
    with respx.mock(), pytest.raises(ProfileNotActiveError):
        gateway.embed_passages(expected, ["text"])


def test_the_active_embed_identity_holds_what_shapes_its_vectors() -> None:
    profile = embed_profile(
        dimensions=384, query_prefix="query: ", passage_prefix="passage: ", max_input_chars=900
    )
    assert gateway.active_embed_identity() == EmbedProfileIdentity(
        public_id=profile.public_id,
        model_name=profile.model_name,
        dimensions=384,
        query_prefix="query: ",
        passage_prefix="passage: ",
        max_input_chars=900,
    )


def test_without_an_active_embed_profile_there_is_no_embed_identity() -> None:
    assert gateway.active_embed_identity() is None


def test_rerank_and_explain_name_the_profile_that_answered() -> None:
    reranker = make_active_profile(ModelRole.RERANK, AdapterKind.COHERE_COMPATIBLE_RERANK, BASE_URL)
    chat = make_active_profile(ModelRole.CHAT, AdapterKind.OPENAI_COMPATIBLE, BASE_URL)
    with respx.mock() as router:
        router.post(BASE_URL + "/rerank").mock(
            return_value=httpx.Response(
                200, json={"results": [{"index": 0, "relevance_score": 0.5}]}
            )
        )
        router.post(BASE_URL + "/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "Why."}}]})
        )
        reranking = gateway.rerank(ProfileIdentity.of(reranker), "query", ["text"])
        explanation = gateway.explain(ProfileIdentity.of(chat), "system", "user", 10)
    assert reranking.answered_by == AnsweringIdentity(
        ProfileIdentity(reranker.public_id, reranker.model_name), ModelNameSource.NAMED_IN_CALL
    )
    assert explanation.answered_by == AnsweringIdentity(
        ProfileIdentity(chat.public_id, chat.model_name), ModelNameSource.NAMED_IN_CALL
    )


def test_a_tei_reranker_s_model_name_is_marked_as_declared_by_the_operator() -> None:
    reranker = make_active_profile(ModelRole.RERANK, AdapterKind.TEI_RERANK, BASE_URL)
    with respx.mock() as router:
        router.post(BASE_URL + "/rerank").mock(
            return_value=httpx.Response(200, json=[{"index": 0, "score": 0.5}])
        )
        reranking = gateway.rerank(ProfileIdentity.of(reranker), "query", ["text"])
    assert reranking.answered_by == AnsweringIdentity(
        ProfileIdentity(reranker.public_id, reranker.model_name),
        ModelNameSource.DECLARED_BY_OPERATOR,
    )


def test_the_gateway_still_takes_ordinary_attributes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway, "adapter_kind_serves", lambda *_args: False)

    assert not gateway.adapter_kind_serves(AdapterKind.OPENAI_COMPATIBLE, ModelRole.EMBED)


def test_any_other_http_error_makes_the_provider_unavailable_without_a_retry() -> None:
    embed_profile()
    with respx.mock() as router:
        route = router.post(EMBEDDINGS).mock(side_effect=httpx.DecodingError("bad body"))
        with pytest.raises(ProviderUnavailableError, match="could not be read"):
            gateway.embed_passages(active_embed(), ["text"])
    assert route.call_count == 1
