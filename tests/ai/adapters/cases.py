"""One case per adapter, so that the tests of what every adapter shares (retries, timeouts,
refused and malformed replies) run against each of them through the gateway."""

from collections.abc import Callable
from dataclasses import dataclass

from kanon.ai import gateway
from kanon.ai.models import AdapterKind, ModelProfile, ModelRole
from tests.ai.expected import active, active_embed
from tests.factories import make_active_profile

BASE_URL = "http://127.0.0.1:8001/v1"


@dataclass(frozen=True)
class AdapterCase:
    name: str
    role: ModelRole
    adapter_kind: AdapterKind
    path: str
    good_reply: object
    call: Callable[[], object]
    expected: object

    @property
    def url(self) -> str:
        return BASE_URL + self.path

    def activate(self) -> ModelProfile:
        return make_active_profile(self.role, self.adapter_kind, BASE_URL)


CASES = [
    AdapterCase(
        name="openai_embed",
        role=ModelRole.EMBED,
        adapter_kind=AdapterKind.OPENAI_COMPATIBLE,
        path="/embeddings",
        good_reply={"data": [{"index": 0, "embedding": [0.6, 0.8]}]},
        call=lambda: gateway.embed_passages(active_embed(), ["first"]),
        expected=[[0.6, 0.8]],
    ),
    AdapterCase(
        name="openai_chat",
        role=ModelRole.CHAT,
        adapter_kind=AdapterKind.OPENAI_COMPATIBLE,
        path="/chat/completions",
        good_reply={"choices": [{"message": {"role": "assistant", "content": "Because."}}]},
        call=lambda: gateway.explain(active(ModelRole.CHAT), "system", "user", 50).text,
        expected="Because.",
    ),
    AdapterCase(
        name="tei_rerank",
        role=ModelRole.RERANK,
        adapter_kind=AdapterKind.TEI_RERANK,
        path="/rerank",
        good_reply=[{"index": 0, "score": 0.5}],
        call=lambda: gateway.rerank(active(ModelRole.RERANK), "query", ["first"]).scores,
        expected=[0.5],
    ),
    AdapterCase(
        name="cohere_rerank",
        role=ModelRole.RERANK,
        adapter_kind=AdapterKind.COHERE_COMPATIBLE_RERANK,
        path="/rerank",
        good_reply={"results": [{"index": 0, "relevance_score": 0.5}]},
        call=lambda: gateway.rerank(active(ModelRole.RERANK), "query", ["first"]).scores,
        expected=[0.5],
    ),
]
