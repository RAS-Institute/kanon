"""The plain values that name a model profile, for the callers of the gateway.

A caller that keeps what a model produced (an embedding space's vectors, a run's rerank scores,
a rationale) reads the identity of the active profile once, keeps it with its work, and passes
it to each gateway call. The gateway refuses a call whose expected identity is no longer the
active profile's, and the rerank and chat entries return the identity of the profile that
answered, so a stored model name is the one that answered, and say how
that name is known.

They are values, not rows: `kanon.ai` knows nothing of what a caller builds from them
(docs/ARCHITECTURE.md section 4).
"""

import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from kanon.ai.models import ModelProfile


@dataclass(frozen=True)
class ProfileIdentity:
    """Which profile serves a role, and the model it names."""

    public_id: uuid.UUID
    model_name: str

    @classmethod
    def of(cls, profile: ModelProfile) -> Self:
        return cls(public_id=profile.public_id, model_name=profile.model_name)


@dataclass(frozen=True)
class EmbedProfileIdentity:
    """An embed profile, with every setting of it that shapes the vectors it gives: two calls
    whose identities are equal give comparable vectors. A caller holds all of it, so a change
    of any one setting under the same profile (dimensions measured again after a failed
    connection test, for example) refuses the call instead of mixing vectors.

    `dimensions` is None only for a profile no connection test has measured, which
    `kanon.ai.services.activate_profile` never makes active.
    """

    public_id: uuid.UUID
    model_name: str
    dimensions: int | None
    query_prefix: str
    passage_prefix: str
    max_input_chars: int

    @classmethod
    def of(cls, profile: ModelProfile) -> Self:
        return cls(
            public_id=profile.public_id,
            model_name=profile.model_name,
            dimensions=profile.dimensions,
            query_prefix=profile.query_prefix,
            passage_prefix=profile.passage_prefix,
            max_input_chars=profile.max_input_chars,
        )


class ModelNameSource(StrEnum):
    """How the model name of an answer is known."""

    # The call named the model, and the endpoint answered a request for that name.
    NAMED_IN_CALL = "named_in_call"
    # The endpoint serves the one model it was started with and is not told a name (TEI
    # rerank), so the name is the operator's declaration, as a provider's region is. Runs and
    # reports show it as declared.
    DECLARED_BY_OPERATOR = "declared_by_operator"


@dataclass(frozen=True)
class AnsweringIdentity:
    """The profile that answered a call, and how the model name it carries is known."""

    profile: ProfileIdentity
    model_name_source: ModelNameSource
