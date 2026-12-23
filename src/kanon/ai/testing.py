"""Deterministic stand-ins for the three model roles, for tests. Tests never call a network
(docs/ARCHITECTURE.md section 6).

`use_fake_models()` makes the gateway serve every role from these fakes, through its whole
path: profile resolution, residency, URL check (an IP literal, so no resolver is asked),
retries and the audit event. Nothing outside the tests imports this module: an import-linter
contract refuses any importer in `kanon`.
"""

import hashlib
import math
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Final
from unittest import mock

from kanon.ai import registry, services
from kanon.ai.http import Endpoint
from kanon.ai.models import AdapterKind, ModelProfile, ModelRole, Provider
from kanon.ai.residency import Region
from kanon.audit.origins import Origin, declared_origin

DEFAULT_DIMENSIONS: Final = 384

_WORD: Final = re.compile(r"\w+")


class HashEmbedder:
    """Unit vectors that depend only on the text.

    The trick that makes them useful for ranking tests is feature hashing: each lowercased word
    of the text adds +1 or -1 to one coordinate, both chosen by a hash of the word, and the sum
    is normalised. Two texts that share words share those coordinates, so their cosine
    similarity grows with the words they share; texts with no word in common score near 0.
    A text with no word at all, or whose words cancel out (two of them adding +1 and -1 to the
    same coordinate), is hashed whole, so it still gets a unit vector.
    """

    def __init__(self, dimensions: int = DEFAULT_DIMENSIONS) -> None:
        self.dimensions = dimensions

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def _vector(self, text: str) -> list[float]:
        vector = self._hashed(_WORD.findall(text.lower()))
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            # A single feature never cancels, so the whole text always gives norm 1.
            return self._hashed([text])
        return [value / norm for value in vector]

    def _hashed(self, features: list[str]) -> list[float]:
        vector = [0.0] * self.dimensions
        for feature in features:
            digest = hashlib.sha256(feature.encode()).digest()
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[int.from_bytes(digest[:4], "big") % self.dimensions] += sign
        return vector


@dataclass
class FixedReranker:
    """Scores each document from `scores`, by its exact text, and `default` otherwise."""

    scores: Mapping[str, float] = field(default_factory=dict)
    default: float = 0.0

    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:  # noqa: ARG002 -- the protocol's signature; the score depends on the document only
        return [self.scores.get(document, self.default) for document in documents]


class EchoChat:
    """Replies with the user message, so a test can see what the chat role was asked."""

    def complete(self, system: str, user: str, max_tokens: int) -> str:  # noqa: ARG002 -- the protocol's signature; the echo needs the user message only
        return user


@dataclass(frozen=True)
class FakeModels:
    """The fakes the gateway serves while `use_fake_models()` is in force."""

    embedder: HashEmbedder
    reranker: FixedReranker
    chat: EchoChat


@contextmanager
def use_fake_models(dimensions: int = DEFAULT_DIMENSIONS) -> Iterator[FakeModels]:
    """Activate a local fake provider's profile for every role and serve them from fakes.

    Needs the database; the profiles stay active until the test's transaction ends. The test
    activates them as the operator at the command line, the one actor without a user the
    services accept (`kanon.audit.origins.is_operator`), wherever it installs the fakes.
    """
    fakes = FakeModels(HashEmbedder(dimensions), FixedReranker(), EchoChat())
    kind = AdapterKind.OPENAI_COMPATIBLE
    # The fakes are in the tables before the profiles are activated, because activation refuses
    # a role the provider's adapter kind cannot serve.
    with (
        mock.patch.dict(registry.EMBEDDERS, {kind: _returns(fakes.embedder)}),
        mock.patch.dict(registry.RERANKERS, {kind: _returns(fakes.reranker)}),
        mock.patch.dict(registry.CHAT_MODELS, {kind: _returns(fakes.chat)}),
    ):
        provider = Provider.objects.create(
            name="Fake models",
            adapter_kind=kind,
            base_url="http://127.0.0.1:9/v1",
            region=Region.LOCAL,
            is_enabled=True,
        )
        for role in ModelRole:
            profile = ModelProfile.objects.create(
                provider=provider,
                role=role,
                model_name=f"fake-{role}",
                dimensions=dimensions if role == ModelRole.EMBED else None,
                max_batch=64,
                max_input_chars=4000,
            )
            with declared_origin(Origin.CLI):
                services.activate_profile(None, profile)
        yield fakes


def _returns[Fake](fake: Fake) -> Callable[..., Fake]:
    def factory(_endpoint: Endpoint, *_settings: object) -> Fake:
        return fake

    return factory
