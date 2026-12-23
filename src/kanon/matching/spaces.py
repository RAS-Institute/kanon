"""The current embedding space: the one the active embed profile and this Kanon's chunker and
parsers define.

A change of any part of the fingerprint gives a new space, and the vectors of the old one stay
as they were: a new model, new dimensions or prefixes, a new `max_input_chars` (which changes
what is cut off before embedding), another profile (a provider whose endpoint moved is served
only by a new profile, `kanon.ai.services.update_provider`), a new chunker or parser version,
a new rule for the text sent to the model (`embedded_text`).
"""

from collections.abc import Mapping
from typing import Final

from kanon.ai import gateway
from kanon.ai.identity import EmbedProfileIdentity
from kanon.ai.models import ModelProfile
from kanon.documents.chunking import CHUNKER_VERSION
from kanon.documents.selectors import parser_versions
from kanon.matching.models import EmbeddingSpace
from kanon_catalogue.hashing import exact_hash
from kanon_catalogue.normalise import normalise

# Names what `embedded_text` does; change it with that function. A change to `normalise` itself
# comes with a new `CHUNKER_VERSION` (`kanon_catalogue.normalise`), which the fingerprint holds.
TEXT_RULE: Final = "normalised"


def embedded_text(text: str) -> str:
    """The text the embedding model is sent for a passage or a catalogue record: the normalised
    text that its stored hash covers. Texts with one hash therefore have one vector, whichever
    was embedded first (docs/ARCHITECTURE.md constraint 9)."""
    return normalise(text)


def current_space() -> EmbeddingSpace | None:
    """The space of the active embed profile and this Kanon's chunker and parsers, created on
    first use; None while no embed profile is active."""
    identity = gateway.active_embed_identity()
    if identity is None or identity.dimensions is None:
        return None
    versions = parser_versions()
    space, _ = EmbeddingSpace.objects.get_or_create(
        fingerprint=_fingerprint(identity, CHUNKER_VERSION, versions),
        defaults={
            "model_profile": ModelProfile.objects.get(public_id=identity.public_id),
            "profile_public_id": identity.public_id,
            "model_name": identity.model_name,
            "dimensions": identity.dimensions,
            "query_prefix": identity.query_prefix,
            "passage_prefix": identity.passage_prefix,
            "max_input_chars": identity.max_input_chars,
            "chunker_version": CHUNKER_VERSION,
            "parser_versions": versions,
        },
    )
    return space


def takes_new_vectors(space: EmbeddingSpace) -> bool:
    """Whether the space was made under the present text rule. Its vectors were made of text
    prepared in another way when it was not, and new ones are never mixed with them."""
    return space.fingerprint == _fingerprint(
        space.expected_identity(), space.chunker_version, space.parser_versions
    )


def _fingerprint(
    identity: EmbedProfileIdentity, chunker_version: str, versions: Mapping[str, str]
) -> str:
    """The hash of everything that shapes a space's vectors."""
    return exact_hash(
        {
            "profile_public_id": str(identity.public_id),
            "model_name": identity.model_name,
            "dimensions": identity.dimensions,
            "query_prefix": identity.query_prefix,
            "passage_prefix": identity.passage_prefix,
            "max_input_chars": identity.max_input_chars,
            "chunker_version": chunker_version,
            "parser_versions": dict(versions),
            "text_rule": TEXT_RULE,
        }
    )
