"""The identity a gateway caller holds: the active profile's, read as a caller reads it."""

from kanon.ai import gateway
from kanon.ai.identity import EmbedProfileIdentity, ProfileIdentity
from kanon.ai.models import ModelRole


def active_embed() -> EmbedProfileIdentity:
    identity = gateway.active_embed_identity()
    assert identity is not None
    return identity


def active(role: ModelRole) -> ProfileIdentity:
    identity = gateway.active_identity(role)
    assert identity is not None
    return identity
