"""The OpenAI-compatible embedder: its request, and the replies it refuses."""

import json

import httpx
import pytest
import respx

from kanon.ai import gateway
from kanon.ai.errors import ProviderUnavailableError
from kanon.ai.models import AdapterKind, ModelRole
from tests.ai.adapters.cases import BASE_URL
from tests.ai.expected import active_embed
from tests.factories import make_active_profile

pytestmark = pytest.mark.django_db
URL = BASE_URL + "/embeddings"


def embedding(index: int, vector: list[float]) -> dict[str, object]:
    return {"object": "embedding", "index": index, "embedding": vector}


def test_vectors_come_back_in_input_order_whatever_the_reply_order() -> None:
    profile = make_active_profile(ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, BASE_URL)
    reply = {"object": "list", "data": [embedding(1, [0.0, 1.0]), embedding(0, [1.0, 0.0])]}
    with respx.mock() as router:
        route = router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        vectors = gateway.embed_passages(active_embed(), ["first", "second"])
    assert vectors == [[1.0, 0.0], [0.0, 1.0]]
    assert json.loads(route.calls.last.request.content) == {
        "model": profile.model_name,
        "input": ["first", "second"],
    }


def test_a_reply_with_fewer_vectors_than_texts_is_refused() -> None:
    make_active_profile(ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, BASE_URL)
    reply = {"data": [embedding(0, [1.0, 0.0])]}
    with respx.mock() as router:
        router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        with pytest.raises(ProviderUnavailableError, match="2 texts were sent and 1 vectors"):
            gateway.embed_passages(active_embed(), ["first", "second"])


def test_a_reply_with_a_repeated_index_is_refused() -> None:
    make_active_profile(ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, BASE_URL)
    reply = {"data": [embedding(0, [1.0, 0.0]), embedding(0, [0.0, 1.0])]}
    with respx.mock() as router:
        router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        with pytest.raises(ProviderUnavailableError, match="vectors came back"):
            gateway.embed_passages(active_embed(), ["first", "second"])


def test_vectors_of_other_dimensions_than_the_profile_declares_are_refused() -> None:
    make_active_profile(ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, BASE_URL, dimensions=3)
    reply = {"data": [embedding(0, [1.0, 0.0])]}
    with respx.mock() as router:
        router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        with pytest.raises(ProviderUnavailableError, match="2 dimensions where 3"):
            gateway.embed_passages(active_embed(), ["first"])


def test_vectors_of_unequal_lengths_are_refused_when_dimensions_are_not_yet_known() -> None:
    make_active_profile(ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, BASE_URL)
    reply = {"data": [embedding(0, [1.0, 0.0]), embedding(1, [1.0, 0.0, 0.0])]}
    with respx.mock() as router:
        router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        with pytest.raises(ProviderUnavailableError, match="dimensions"):
            gateway.embed_passages(active_embed(), ["first", "second"])


def test_a_vector_of_strings_is_refused() -> None:
    make_active_profile(ModelRole.EMBED, AdapterKind.OPENAI_COMPATIBLE, BASE_URL)
    reply = {"data": [{"index": 0, "embedding": ["1.0", "0.0"]}]}
    with respx.mock() as router:
        router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        with pytest.raises(ProviderUnavailableError, match="expected format"):
            gateway.embed_passages(active_embed(), ["first"])
