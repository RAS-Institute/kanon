"""`OpenAICompatibleEmbedder`: the OpenAI embeddings wire format, which OpenRouter, Mistral,
Ollama, vLLM, llama.cpp server and text-embeddings-inference also speak.

`POST {base}/embeddings` with `{"model", "input": [...]}`; the reply's `data[i].embedding` is
the vector of input `data[i].index`.
"""

from collections.abc import Sequence

from django.utils.translation import gettext as _
from pydantic import BaseModel

from kanon.ai.adapters import reply_limits
from kanon.ai.errors import ProviderResponseError
from kanon.ai.http import Endpoint, post_json


class _Embedding(BaseModel, strict=True):
    index: int
    embedding: list[float]


class _EmbeddingsReply(BaseModel, strict=True):
    data: list[_Embedding]


class OpenAICompatibleEmbedder:
    """Embeds texts with one model of an OpenAI-compatible endpoint. With `dimensions` None
    (not yet known: the connection test fills it), every vector must still have the
    same length."""

    def __init__(self, endpoint: Endpoint, model: str, dimensions: int | None) -> None:
        self._endpoint = endpoint
        self._model = model
        self._dimensions = dimensions

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        reply = post_json(
            self._endpoint,
            "/embeddings",
            {"model": self._model, "input": list(texts)},
            _EmbeddingsReply,
            reply_limits.embeddings(len(texts), self._dimensions),
        )
        items = sorted(reply.data, key=lambda item: item.index)
        if [item.index for item in items] != list(range(len(texts))):
            raise ProviderResponseError(
                _("%(asked)d texts were sent and %(got)d vectors came back.")
                % {"asked": len(texts), "got": len(items)}
            )
        vectors = [item.embedding for item in items]
        self._refuse_wrong_lengths(vectors)
        return vectors

    def _refuse_wrong_lengths(self, vectors: list[list[float]]) -> None:
        expected = self._dimensions or (len(vectors[0]) if vectors else 0)
        lengths = {len(vector) for vector in vectors}
        if lengths - {expected} or expected == 0:
            raise ProviderResponseError(
                _("the vectors have %(lengths)s dimensions where %(expected)d were expected.")
                % {"lengths": ", ".join(map(str, sorted(lengths))), "expected": expected}
            )
