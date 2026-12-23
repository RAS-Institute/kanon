"""The largest reply each wire format may send for a request, so that `kanon.ai.http.post_json`
can refuse a larger one before holding it.

Each limit is sized for the largest legitimate reply, written out generously as JSON (pretty
printed, every character escaped), plus an envelope for the fields Kanon does not read (ids,
usage counts, the model's name). A reply over its limit is not one Kanon asked for.
"""

from collections.abc import Sequence
from typing import Final

# The fields around the results: object names, ids, usage counts, the model name.
_ENVELOPE_BYTES: Final = 64 * 1024
# One result's own fields (its index, its object name) and punctuation.
_RESULT_BYTES: Final = 256
# A float as JSON text ("-1.2345678901234567e-05", 23 characters) with its separator and a
# pretty-printer's indentation.
_NUMBER_BYTES: Final = 48
# A character escaped as JSON at its longest: a surrogate pair, "\ud83d\ude00".
_ESCAPED_CHAR_BYTES: Final = 12
# A token of generated text at its longest: about 8 characters, each escaped.
_TOKEN_BYTES: Final = 8 * _ESCAPED_CHAR_BYTES
# The length assumed for a vector before a connection test has measured it: above every
# embedding model Kanon is likely to be configured with (multilingual-e5-small has 384).
_UNMEASURED_DIMENSIONS: Final = 8192


def embeddings(text_count: int, dimensions: int | None) -> int:
    """Vectors of `dimensions` numbers, one per text."""
    vector_bytes = (dimensions or _UNMEASURED_DIMENSIONS) * _NUMBER_BYTES
    return _ENVELOPE_BYTES + text_count * (_RESULT_BYTES + vector_bytes)


def rerank_scores(documents: Sequence[str]) -> int:
    """A score per document; also room for each document's text, which some rerankers send
    back with its score."""
    echoed = sum(len(document) for document in documents) * _ESCAPED_CHAR_BYTES
    return _ENVELOPE_BYTES + len(documents) * _RESULT_BYTES + echoed


def chat_reply(max_tokens: int) -> int:
    """One message of at most `max_tokens` tokens."""
    return _ENVELOPE_BYTES + max_tokens * _TOKEN_BYTES
