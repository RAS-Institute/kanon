"""The one text normalisation of the catalogue.

Hashing and quote verification both use it, so that a quotation is found in its snapshot by
the same rule that decides whether two records are the same content. Passage hashes use it too
(`kanon.documents.chunking`): a change to it changes every passage's `text_hash`, so it
needs a `CHUNKER_VERSION` bump, which the chunker's golden test asks for.
"""

import re
import unicodedata

SOFT_HYPHEN = "\u00ad"
_WHITESPACE_RUN = re.compile(r"\s+")


def normalise(text: str) -> str:
    """Unicode NFC, soft hyphens removed, whitespace runs collapsed to one space, ends trimmed.

    Soft hyphens are invisible layout hints that text extraction keeps; a person copying the
    quotation does not see them, so they must not decide whether it matches.
    """
    composed = unicodedata.normalize("NFC", text)
    without_soft_hyphens = composed.replace(SOFT_HYPHEN, "")
    return _WHITESPACE_RUN.sub(" ", without_soft_hyphens).strip()
