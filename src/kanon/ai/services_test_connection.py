"""The connection test of a model profile: one small call with fixed text, whose result staff
see and the audit log keeps.

The call goes through the gateway's one probe entry (`kanon.ai.gateway.probe`), which makes the
checks every call makes: the provider's enabled flag, the residency policy and the URL check
(docs/ARCHITECTURE.md constraint 4). The text it sends is fixed and holds nothing from any
organisation's documents.

For an embed profile the test measures the dimensions and records them on the profile, and a
test whose call failed clears them, so that recorded dimensions always mean "the latest test
that made its call passed". `services.activate_profile` requires them. A failed test of the
active embed profile takes it out of service, because an active embed profile without dimensions
would accept vectors of any length.

A test the gateway refused before any call (the provider is disabled, or the residency policy or the
URL check forbids it) found out nothing about the model: it leaves the profile as it was.
"""

import dataclasses
import time
from dataclasses import dataclass
from typing import Final

from django.db import transaction

from kanon.accounts.models import User
from kanon.ai.errors import AiError, ProviderUnavailableError
from kanon.ai.gateway.probe import probe
from kanon.ai.models import ModelProfile, ModelRole
from kanon.ai.services import deactivate_profile, require_staff
from kanon.audit import actions
from kanon.audit import services as audit

# The part of a chat reply shown to staff; the reply is untrusted text and is never stored.
CHAT_REPLY_SHOWN_CHARS: Final = 80


@dataclass(frozen=True)
class ConnectionTestResult:
    """What one connection test found. `error` is the reason a user can read when it did not
    succeed, and `refused` says that the gateway refused it before any call to the provider; the
    other fields hold what the role's call measured, and stay None for the other roles."""

    succeeded: bool
    duration_ms: int = 0
    error: str = ""
    refused: bool = False
    dimensions: int | None = None
    score: float | None = None
    # Machine-generated text: shown escaped and labelled so, never parsed or stored.
    reply: str | None = None


def run_connection_test(actor: User | None, profile: ModelProfile) -> ConnectionTestResult:
    """Call the profile's model once with fixed text and record the result; staff only.

    Whatever the provider answers, the result is returned and audited: a refusal by the
    gateway or the provider is a result that did not succeed, with the gateway's reason, which
    never holds the API key or the text exchanged.
    """
    require_staff(actor)
    started = time.monotonic()
    try:
        answer = probe(profile)
    except ProviderUnavailableError as error:
        # The one error the gateway raises once it has called the provider.
        result = ConnectionTestResult(succeeded=False, error=str(error))
    except AiError as error:
        result = ConnectionTestResult(succeeded=False, error=str(error), refused=True)
    else:
        result = ConnectionTestResult(
            succeeded=True,
            dimensions=answer.dimensions,
            score=answer.score,
            reply=None if answer.reply is None else answer.reply[:CHAT_REPLY_SHOWN_CHARS],
        )
    result = dataclasses.replace(result, duration_ms=round((time.monotonic() - started) * 1000))
    _record(actor, profile, result)
    return result


def _record(actor: User | None, profile: ModelProfile, result: ConnectionTestResult) -> None:
    """Record the test's verdict on an embed profile's dimensions, and audit the test.

    A refused test changes nothing. A passing test fills dimensions not yet recorded.
    Dimensions already recorded are not replaced: the gateway passes them to the embedder, which
    refuses vectors of another length, so a test that measured a different length did not pass,
    and cleared them. The other way they are cleared is a change of the provider's endpoint
    (`services.update_provider`).
    """
    with transaction.atomic():
        stored = ModelProfile.objects.select_for_update().get(pk=profile.pk)
        if stored.role == ModelRole.EMBED and not result.refused:
            _record_dimensions(actor, stored, result)
        audit.record(
            actor,
            actions.MODEL_PROFILE_CONNECTION_TESTED,
            stored,
            {
                "profile": str(stored.public_id),
                "role": stored.role,
                "model_name": stored.model_name,
                "succeeded": result.succeeded,
                "refused": result.refused,
                "duration_ms": result.duration_ms,
                "dimensions": result.dimensions,
                "score": result.score,
                "error": result.error,
            },
            None,
        )


def _record_dimensions(
    actor: User | None, stored: ModelProfile, result: ConnectionTestResult
) -> None:
    if result.succeeded:
        if stored.dimensions is None:
            stored.dimensions = result.dimensions
            stored.save(update_fields=["dimensions"])
        return
    if stored.is_active:
        stored = deactivate_profile(actor, stored)
    stored.dimensions = None
    stored.save(update_fields=["dimensions"])
