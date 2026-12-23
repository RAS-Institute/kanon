"""The calls the gateway makes, for whichever profile its entries chose: the checks, the retries and
the audit event of docs/ARCHITECTURE.md section 6. Imported only inside `kanon.ai.gateway` (an
import contract keeps it so); callers use the package's entries.

On every call:

1. refuses a disabled provider, and applies the residency policy, so a policy or a declared
   region changed after the profile was activated still takes effect;
2. checks the base URL again and connects only to the addresses that check judged;
3. calls the adapter within the call limits, retrying on 429, 5xx and timeouts with
   exponential backoff, and raises `ProviderUnavailableError` with the provider's name once
   the attempts are spent or the next one could not end by the call's deadline;
4. writes one audit event: provider, model, role, item count, truncation count, duration and
   outcome. Never the text sent or received.

For every role, no text sent is longer than the profile's `max_input_chars`: a longer one is cut
and counted. Embedding and reranking send at most `max_batch` texts per request; a chat call
sends one conversation.
"""

import functools
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final

from kanon.ai import registry, residency
from kanon.ai.errors import (
    AiError,
    BaseUrlRefusedError,
    ProfileNotActiveError,
    ProviderCallError,
    ProviderDisabledError,
    ProviderUnavailableError,
    ResidencyViolationError,
)
from kanon.ai.http import Deadline, Endpoint
from kanon.ai.identity import EmbedProfileIdentity, ProfileIdentity
from kanon.ai.models import ModelProfile, ModelRole, Provider
from kanon.ai.secrets import reveal_api_key
from kanon.ai.selectors import active_profile
from kanon.ai.urlcheck import validate_base_url
from kanon.audit import actions
from kanon.audit import services as audit

# Waits between attempts: 1 s after the first, 2 s after the second.
FIRST_BACKOFF_SECONDS: Final = 1.0


@dataclass(frozen=True)
class CallLimits:
    """How many attempts a call makes, how long each read of a reply may wait, and the
    deadline of the whole call, every batch and attempt of it (`kanon.ai.http.Deadline`)."""

    attempts: int
    read_timeout_seconds: float
    deadline_seconds: float


# The limits of every call made for the work itself (embedding, reranking, a rationale), which
# runs in the worker and can wait. A call ends at most 60 s after its 300 s deadline, so a
# provider that answers a byte at a time holds a worker for at most six minutes.
WORK_CALL_LIMITS: Final = CallLimits(attempts=3, read_timeout_seconds=60.0, deadline_seconds=300.0)

# The outcome an audit event records for each error a call can end with; any other AiError is
# recorded as "refused".
_OUTCOMES: Final[dict[type[AiError], str]] = {
    ProviderDisabledError: "provider_disabled",
    ResidencyViolationError: "refused_by_residency_policy",
    BaseUrlRefusedError: "base_url_refused",
    ProviderUnavailableError: "provider_unavailable",
}


@dataclass(frozen=True)
class _Counts:
    items: int
    truncated: int = 0


def rerank(
    profile: ModelProfile, query: str, documents: Sequence[str], limits: CallLimits
) -> list[float]:
    """One score per document, in order, from the profile's reranker. A cut query is counted
    once, however many batches it is sent with."""
    if not documents:
        return []
    [cut_query, *inputs], truncated = _cut([query, *documents], profile.max_input_chars)
    counts = _Counts(items=len(documents), truncated=truncated)
    with _audited_call(profile, counts, limits) as endpoint:
        reranker = registry.reranker_factory(profile.provider.adapter_kind)(
            endpoint, profile.model_name
        )
        return _in_batches(
            profile, functools.partial(reranker.rerank, cut_query), inputs, endpoint, limits
        )


def complete(
    profile: ModelProfile, system: str, user: str, max_tokens: int, limits: CallLimits
) -> str:
    """The profile's chat model's reply to the two messages, each cut like any other input."""
    [cut_system, cut_user], truncated = _cut([system, user], profile.max_input_chars)
    with _audited_call(profile, _Counts(items=1, truncated=truncated), limits) as endpoint:
        chat = registry.chat_model_factory(profile.provider.adapter_kind)(
            endpoint, profile.model_name
        )
        return _with_retries(
            profile.provider,
            functools.partial(chat.complete, cut_system, cut_user, max_tokens),
            endpoint,
            limits,
        )


def answering_profile(
    role: ModelRole, expected: ProfileIdentity | EmbedProfileIdentity
) -> ModelProfile:
    """The active profile of the role, when its identity is the one the caller expects; raise
    `ProfileNotActiveError` otherwise, and when the role has no active profile.

    The profile returned is the one the call uses, whatever is activated while it runs, so
    what it answers is always the expected profile's work."""
    profile = active_profile(role)
    if profile is None or type(expected).of(profile) != expected:
        raise ProfileNotActiveError(role, expected.model_name)
    return profile


def embed(
    profile: ModelProfile, prefix: str, texts: Sequence[str], limits: CallLimits
) -> list[list[float]]:
    """One vector per text, in order, with `prefix` before each text."""
    if not texts:
        return []
    inputs, truncated = _cut([prefix + text for text in texts], profile.max_input_chars)
    counts = _Counts(items=len(texts), truncated=truncated)
    with _audited_call(profile, counts, limits) as endpoint:
        embedder = registry.embedder_factory(profile.provider.adapter_kind)(
            endpoint, profile.model_name, profile.dimensions
        )
        return _in_batches(profile, embedder.embed, inputs, endpoint, limits)


def _cut(texts: Sequence[str], limit: int) -> tuple[list[str], int]:
    """The texts, each at most `limit` characters long, and how many of them were cut."""
    return [text[:limit] for text in texts], sum(len(text) > limit for text in texts)


def _in_batches[Result](
    profile: ModelProfile,
    call: Callable[[Sequence[str]], list[Result]],
    inputs: Sequence[str],
    endpoint: Endpoint,
    limits: CallLimits,
) -> list[Result]:
    """One result per input, in order, asked for at most `max_batch` inputs at a time."""
    results: list[Result] = []
    for start in range(0, len(inputs), profile.max_batch):
        batch = inputs[start : start + profile.max_batch]
        results.extend(
            _with_retries(profile.provider, functools.partial(call, batch), endpoint, limits)
        )
    return results


@contextmanager
def _audited_call(profile: ModelProfile, counts: _Counts, limits: CallLimits) -> Iterator[Endpoint]:
    """Check the provider, yield its endpoint for the call, and record the call's audit event
    whatever its outcome."""
    started = time.monotonic()
    deadline = Deadline.starting_now(limits.deadline_seconds)
    outcome = "interrupted"
    try:
        yield _checked_endpoint(profile.provider, limits, deadline)
        outcome = "completed"
    except AiError as error:
        outcome = _OUTCOMES.get(type(error), "refused")
        raise
    finally:
        audit.record(
            None,
            actions.MODEL_CALLED,
            profile,
            {
                "provider": str(profile.provider.public_id),
                "model_name": profile.model_name,
                "role": profile.role,
                "items": counts.items,
                "truncated": counts.truncated,
                "duration_ms": round((time.monotonic() - started) * 1000),
                "outcome": outcome,
            },
            None,
        )


def _checked_endpoint(provider: Provider, limits: CallLimits, deadline: Deadline) -> Endpoint:
    if not provider.is_enabled:
        raise ProviderDisabledError(provider.name)
    residency.check(provider)
    addresses = validate_base_url(provider.base_url, provider.region)
    return Endpoint(
        provider.base_url,
        reveal_api_key(provider),
        addresses,
        limits.read_timeout_seconds,
        deadline,
    )


def _with_retries[Result](
    provider: Provider, call: Callable[[], Result], endpoint: Endpoint, limits: CallLimits
) -> Result:
    attempt = 1
    while True:
        pause = FIRST_BACKOFF_SECONDS * 2 ** (attempt - 1)
        try:
            return call()
        except ProviderCallError as error:
            spent = attempt >= limits.attempts or endpoint.deadline.remaining() <= pause
            if not error.retryable or spent:
                raise ProviderUnavailableError(provider.name, error.reason) from error
        time.sleep(pause)
        attempt += 1
