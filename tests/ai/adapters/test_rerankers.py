"""The TEI and Cohere-compatible rerankers: their requests, and the replies they refuse.
Both formats reply ordered by score; the gateway returns scores in input order."""

import json

import httpx
import pytest
import respx

from kanon.ai import gateway
from kanon.ai.errors import ProviderUnavailableError
from kanon.ai.models import AdapterKind, ModelRole
from tests.ai.adapters.cases import BASE_URL
from tests.ai.expected import active
from tests.factories import make_active_profile

pytestmark = pytest.mark.django_db
URL = BASE_URL + "/rerank"


def test_tei_scores_come_back_in_input_order() -> None:
    make_active_profile(ModelRole.RERANK, AdapterKind.TEI_RERANK, BASE_URL)
    reply = [{"index": 1, "score": 0.9}, {"index": 0, "score": 0.2}]
    with respx.mock() as router:
        route = router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        scores = gateway.rerank(active(ModelRole.RERANK), "backups", ["first", "second"]).scores
    assert scores == [0.2, 0.9]
    assert json.loads(route.calls.last.request.content) == {
        "query": "backups",
        "texts": ["first", "second"],
    }


def test_cohere_scores_come_back_in_input_order() -> None:
    profile = make_active_profile(ModelRole.RERANK, AdapterKind.COHERE_COMPATIBLE_RERANK, BASE_URL)
    reply = {
        "id": "r1",
        "results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.2}],
    }
    with respx.mock() as router:
        route = router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        scores = gateway.rerank(active(ModelRole.RERANK), "backups", ["first", "second"]).scores
    assert scores == [0.2, 0.9]
    assert json.loads(route.calls.last.request.content) == {
        "model": profile.model_name,
        "query": "backups",
        "documents": ["first", "second"],
        "top_n": 2,
    }


@pytest.mark.parametrize(
    ("adapter_kind", "reply"),
    [
        (AdapterKind.TEI_RERANK, [{"index": 0, "score": 0.9}]),
        (AdapterKind.TEI_RERANK, [{"index": 0, "score": 0.9}, {"index": 0, "score": 0.1}]),
        (AdapterKind.COHERE_COMPATIBLE_RERANK, {"results": [{"index": 0, "relevance_score": 1}]}),
        (
            AdapterKind.COHERE_COMPATIBLE_RERANK,
            {"results": [{"index": 0, "relevance_score": 1}, {"index": 2, "relevance_score": 0}]},
        ),
    ],
)
def test_a_reply_that_does_not_score_each_document_once_is_refused(
    adapter_kind: AdapterKind, reply: object
) -> None:
    make_active_profile(ModelRole.RERANK, adapter_kind, BASE_URL)
    with respx.mock() as router:
        router.post(URL).mock(return_value=httpx.Response(200, json=reply))
        with pytest.raises(ProviderUnavailableError, match="not one for each"):
            gateway.rerank(active(ModelRole.RERANK), "backups", ["first", "second"])
