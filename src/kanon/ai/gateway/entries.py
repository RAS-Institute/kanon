"""The gateway's entries, which `kanon.ai.gateway` re-exports by name and nothing else does.

Each work entry here takes the identity of the profile its caller expects
(`kanon.ai.identity`), calls that profile only while it is the active one of its role, and
calls it within the limits of work done in the worker. The rerank and chat entries return the
identity of the profile that answered with what it answered. Every call
makes the checks of `kanon.ai.gateway.calls` and writes its audit event.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from kanon.ai import registry
from kanon.ai.gateway import calls
from kanon.ai.identity import AnsweringIdentity, EmbedProfileIdentity, ProfileIdentity
from kanon.ai.models import ModelProfile, ModelRole
from kanon.ai.selectors import active_profile


@dataclass(frozen=True)
class Reranking:
    """One score per document, in input order, and the profile whose model gave them."""

    scores: list[float]
    answered_by: AnsweringIdentity


@dataclass(frozen=True)
class Explanation:
    """A chat model's reply, and the profile whose model wrote it. The reply is untrusted
    text: shown escaped and labelled machine-generated, never parsed, and it never changes a
    status, a score, a rank or a report (docs/ARCHITECTURE.md constraint 3)."""

    text: str
    answered_by: AnsweringIdentity


def active_embed_identity() -> EmbedProfileIdentity | None:
    """The active embed profile's identity and the settings that shape its vectors, or None
    when no embed profile is active."""
    profile = active_profile(ModelRole.EMBED)
    return None if profile is None else EmbedProfileIdentity.of(profile)


def active_identity(role: ModelRole) -> ProfileIdentity | None:
    """The identity of the role's active profile, or None when the role has none: with no
    rerank profile, work is not reranked; with no chat profile, nothing is explained."""
    profile = active_profile(role)
    return None if profile is None else ProfileIdentity.of(profile)


def embed_passages(expected: EmbedProfileIdentity, texts: Sequence[str]) -> list[list[float]]:
    """One vector per text, in order, with the expected embed profile's passage prefix.

    The whole call, every batch and retry of it, ends by its deadline: send what one call can
    embed in that time."""
    profile = calls.answering_profile(ModelRole.EMBED, expected)
    return calls.embed(profile, profile.passage_prefix, texts, calls.WORK_CALL_LIMITS)


def embed_queries(expected: EmbedProfileIdentity, texts: Sequence[str]) -> list[list[float]]:
    """One vector per text, in order, with the expected embed profile's query prefix."""
    profile = calls.answering_profile(ModelRole.EMBED, expected)
    return calls.embed(profile, profile.query_prefix, texts, calls.WORK_CALL_LIMITS)


def rerank(expected: ProfileIdentity, query: str, documents: Sequence[str]) -> Reranking:
    """One score per document, in order, from the expected rerank profile."""
    profile = calls.answering_profile(ModelRole.RERANK, expected)
    scores = calls.rerank(profile, query, documents, calls.WORK_CALL_LIMITS)
    return Reranking(scores=scores, answered_by=_answering(profile))


def explain(expected: ProfileIdentity, system: str, user: str, max_tokens: int) -> Explanation:
    """The expected chat profile's reply to one system and one user message."""
    profile = calls.answering_profile(ModelRole.CHAT, expected)
    text = calls.complete(profile, system, user, max_tokens, calls.WORK_CALL_LIMITS)
    return Explanation(text=text, answered_by=_answering(profile))


def adapter_kind_serves(adapter_kind: str, role: ModelRole) -> bool:
    """Whether a provider of this adapter kind can serve the role. The services ask here when a
    profile is created or activated, or its provider's kind changes, so that a profile no
    adapter can serve is refused when it is written and not at its first call; only the gateway
    reads the registry."""
    return registry.serves(adapter_kind, role)


def _answering(profile: ModelProfile) -> AnsweringIdentity:
    return AnsweringIdentity(
        profile=ProfileIdentity.of(profile),
        model_name_source=registry.model_name_source(
            profile.provider.adapter_kind, ModelRole(profile.role)
        ),
    )
