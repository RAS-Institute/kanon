"""The connection test's one call to a model: `probe(profile)`, for a profile active or not.

It is the only gateway entry that takes the caller's profile instead of the active one, so an
import contract allows only `kanon.ai.services_test_connection` to import it: no other module
can call a model through a profile staff have not activated, or have deactivated. The call
makes the same checks as every other (`kanon.ai.gateway.calls`): the provider's enabled flag,
the residency policy and the URL check.

The text sent is fixed here and holds nothing from any organisation's documents.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from kanon.ai.gateway import calls
from kanon.ai.models import ModelProfile, ModelRole

EMBED_TEXTS: Final = (
    "Kanon connection test.",
    "Backups are tested every month and restored once a year.",
)
RERANK_QUERY: Final = "How are backups tested?"
RERANK_DOCUMENT: Final = "Backups are tested every month and restored once a year."
CHAT_SYSTEM: Final = "You answer with exactly one word."
CHAT_USER: Final = "Reply with the word: ready"
# A one-word reply needs a few tokens; the cap keeps a talkative model's test cheap.
CHAT_MAX_TOKENS: Final = 10
# The test runs inside a web request, which the server kills after its worker timeout
# (gunicorn's default is 30 s), and a killed request writes no audit event. One attempt, whose
# connection is shut down at its 15 s deadline however the provider spreads its reply
# (`kanon.ai.http.Deadline`), ends well within that, so the result is always shown and
# audited.
PROBE_LIMITS: Final = calls.CallLimits(attempts=1, read_timeout_seconds=10.0, deadline_seconds=15.0)


@dataclass(frozen=True)
class ProbeAnswer:
    """What the probe of one role measured; the fields of the other roles stay None."""

    dimensions: int | None = None
    score: float | None = None
    # Machine-generated, untrusted text: never parsed or stored.
    reply: str | None = None


def probe(profile: ModelProfile) -> ProbeAnswer:
    """Call the profile's model once with fixed text; raise the gateway's error when the call
    is refused or fails."""
    return _PROBES[ModelRole(profile.role)](profile)


def _probe_embed(profile: ModelProfile) -> ProbeAnswer:
    vectors = calls.embed(profile, profile.passage_prefix, EMBED_TEXTS, PROBE_LIMITS)
    return ProbeAnswer(dimensions=len(vectors[0]))


def _probe_rerank(profile: ModelProfile) -> ProbeAnswer:
    (score,) = calls.rerank(profile, RERANK_QUERY, [RERANK_DOCUMENT], PROBE_LIMITS)
    return ProbeAnswer(score=score)


def _probe_chat(profile: ModelProfile) -> ProbeAnswer:
    reply = calls.complete(
        profile,
        CHAT_SYSTEM,
        CHAT_USER,
        CHAT_MAX_TOKENS,
        PROBE_LIMITS,
    )
    return ProbeAnswer(reply=reply)


_PROBES: Final[dict[ModelRole, Callable[[ModelProfile], ProbeAnswer]]] = {
    ModelRole.EMBED: _probe_embed,
    ModelRole.RERANK: _probe_rerank,
    ModelRole.CHAT: _probe_chat,
}
