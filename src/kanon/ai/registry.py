"""Which adapter serves a provider's adapter kind, for each role: literal tables, no discovery.

A kind missing from a role's table cannot serve that role, and the lookup refuses it. Adding a
provider that speaks one of these formats is configuration; a new table entry is a new wire format
(docs/ARCHITECTURE.md section 6). Only the gateway reads these tables; `kanon.ai.testing` swaps in
fakes for tests.
"""

from collections.abc import Callable, Mapping
from typing import Final

from kanon.ai.adapters.cohere_rerank import CohereCompatibleReranker
from kanon.ai.adapters.openai_chat import OpenAICompatibleChat
from kanon.ai.adapters.openai_embed import OpenAICompatibleEmbedder
from kanon.ai.adapters.tei_rerank import TeiReranker
from kanon.ai.errors import AdapterKindUnsupportedError
from kanon.ai.http import Endpoint
from kanon.ai.identity import ModelNameSource
from kanon.ai.models import AdapterKind, ModelRole
from kanon.ai.protocols import ChatModel, Embedder, Reranker

# Each factory takes the endpoint, the model name and, for an embedder, the dimensions.
type EmbedderFactory = Callable[[Endpoint, str, int | None], Embedder]
type RerankerFactory = Callable[[Endpoint, str], Reranker]
type ChatModelFactory = Callable[[Endpoint, str], ChatModel]

EMBEDDERS: Final[dict[str, EmbedderFactory]] = {
    AdapterKind.OPENAI_COMPATIBLE: OpenAICompatibleEmbedder,
}

RERANKERS: Final[dict[str, RerankerFactory]] = {
    # TEI serves the one model it was started with; the configured name is not sent
    # (MODEL_NAME_NOT_SENT).
    AdapterKind.TEI_RERANK: lambda endpoint, _model: TeiReranker(endpoint),
    AdapterKind.COHERE_COMPATIBLE_RERANK: CohereCompatibleReranker,
}

CHAT_MODELS: Final[dict[str, ChatModelFactory]] = {
    AdapterKind.OPENAI_COMPATIBLE: OpenAICompatibleChat,
}


# The (adapter kind, role) pairs whose adapter does not send the configured model name, so the
# name an answer carries is only what the operator declared.
MODEL_NAME_NOT_SENT: Final[frozenset[tuple[str, ModelRole]]] = frozenset(
    {(AdapterKind.TEI_RERANK, ModelRole.RERANK)}
)

_TABLES: Final[dict[ModelRole, Mapping[str, object]]] = {
    ModelRole.EMBED: EMBEDDERS,
    ModelRole.RERANK: RERANKERS,
    ModelRole.CHAT: CHAT_MODELS,
}


def serves(adapter_kind: str, role: ModelRole) -> bool:
    """Whether a provider of this adapter kind can serve the role: read from the same tables
    the factories are looked up in, so the answer and the lookup cannot disagree."""
    return adapter_kind in _TABLES[role]


def model_name_source(adapter_kind: str, role: ModelRole) -> ModelNameSource:
    """How the model name of an answer from this adapter kind in this role is known."""
    if (adapter_kind, role) in MODEL_NAME_NOT_SENT:
        return ModelNameSource.DECLARED_BY_OPERATOR
    return ModelNameSource.NAMED_IN_CALL


def embedder_factory(adapter_kind: str) -> EmbedderFactory:
    return _lookup(EMBEDDERS, adapter_kind, ModelRole.EMBED)


def reranker_factory(adapter_kind: str) -> RerankerFactory:
    return _lookup(RERANKERS, adapter_kind, ModelRole.RERANK)


def chat_model_factory(adapter_kind: str) -> ChatModelFactory:
    return _lookup(CHAT_MODELS, adapter_kind, ModelRole.CHAT)


def _lookup[Factory](table: Mapping[str, Factory], adapter_kind: str, role: ModelRole) -> Factory:
    try:
        return table[adapter_kind]
    except KeyError:
        raise AdapterKindUnsupportedError(adapter_kind, role) from None
