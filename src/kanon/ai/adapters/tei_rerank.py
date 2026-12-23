"""`TeiReranker`: the text-embeddings-inference `/rerank` wire format.

`POST {base}/rerank` with `{"query", "texts": [...]}`; the reply is a list of
`{"index", "score"}`, ordered by score. TEI serves the one model it was started with, so no
model name is sent.
"""

from collections.abc import Sequence

from pydantic import BaseModel, RootModel

from kanon.ai.adapters import reply_limits
from kanon.ai.adapters.scores import in_input_order
from kanon.ai.http import Endpoint, post_json


class _Rank(BaseModel, strict=True):
    index: int
    score: float


class _RerankReply(RootModel[list[_Rank]]):
    """TEI replies with a bare list of ranks."""


class TeiReranker:
    def __init__(self, endpoint: Endpoint) -> None:
        self._endpoint = endpoint

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        reply = post_json(
            self._endpoint,
            "/rerank",
            {"query": query, "texts": list(documents)},
            _RerankReply,
            reply_limits.rerank_scores(documents),
        )
        return in_input_order([(rank.index, rank.score) for rank in reply.root], len(documents))
