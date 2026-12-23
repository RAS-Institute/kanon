"""What the gateway asks of a model, one protocol per role (docs/ARCHITECTURE.md section 6).

Adapters and test fakes are plain classes that inherit nothing; mypy checks that they conform.
They take and return text and vectors: no adapter knows a requirement or a passage.
"""

from collections.abc import Sequence
from typing import Protocol


class Embedder(Protocol):
    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector per text, in the order of `texts`."""
        ...


class Reranker(Protocol):
    def rerank(self, query: str, documents: Sequence[str]) -> list[float]:
        """One score per document, in the order of `documents`."""
        ...


class ChatModel(Protocol):
    def complete(self, system: str, user: str, max_tokens: int) -> str:
        """The model's reply to one system and one user message."""
        ...
