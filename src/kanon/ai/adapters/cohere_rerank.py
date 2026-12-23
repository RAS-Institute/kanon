"""`CohereCompatibleReranker`: the Cohere `/rerank` wire format, which other hosted rerankers
also speak.

`POST {base}/rerank` with `{"model", "query", "documents": [...], "top_n"}`; the reply's
`results[]` hold `{"index", "relevance_score"}`, ordered by score. `top_n` is the number of
documents, so that every document gets its score.
"""

from collections.abc import Sequence

from pydantic import BaseModel

from kanon.ai.adapters import reply_limits
from kanon.ai.adapters.scores import in_input_order
from kanon.ai.http import Endpoint, post_json


class _Result(BaseModel, strict=True):
    index: int
    relevance_score: float


class _RerankReply(BaseModel, strict=True):
    results: list[_Result]


class CohereCompatibleReranker:
    def __init__(self, endpoint: Endpoint, model: str) -> None:
        self._endpoint = endpoint
        self._model = model

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        reply = post_json(
            self._endpoint,
            "/rerank",
            {
                "model": self._model,
                "query": query,
                "documents": list(documents),
                "top_n": len(documents),
            },
            _RerankReply,
            reply_limits.rerank_scores(documents),
        )
        return in_input_order(
            [(result.index, result.relevance_score) for result in reply.results], len(documents)
        )
