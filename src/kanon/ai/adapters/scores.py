"""Puts a reranker's scores, which come back ordered by score, back in input order."""

from collections.abc import Sequence

from django.utils.translation import gettext as _

from kanon.ai.errors import ProviderResponseError


def in_input_order(scored: Sequence[tuple[int, float]], document_count: int) -> list[float]:
    """The score of each document, in input order, from (document index, score) pairs.
    Refuses a reply that does not score each document exactly once."""
    if sorted(index for index, _score in scored) != list(range(document_count)):
        raise ProviderResponseError(
            _("%(asked)d documents were sent and %(got)d scores came back, not one for each.")
            % {"asked": document_count, "got": len(scored)}
        )
    return [score for _index, score in sorted(scored)]
