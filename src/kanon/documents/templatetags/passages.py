"""How a passage's place in its document is written for a person: its number in reading order,
then its pages ("p. 4", or a range with an en dash) and its headings, outermost first, joined
by a single right-pointing angle quotation mark ("Backup policy", "Restore testing")."""

from collections.abc import Sequence

from django import template
from django.utils.translation import gettext as _

from kanon.documents.models import Passage

register = template.Library()

HEADING_SEPARATOR = " \N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK} "
PART_SEPARATOR = " \N{MIDDLE DOT} "


@register.filter
def passage_locator(passage: Passage) -> str:
    """The passage's number, then its pages and its headings where the document has them.

    A document with neither pages nor headings (a Markdown file without headings) has only the
    number, which is then the reference a person cites.
    """
    place = place_in_document(
        passage.locator.get("page_start"),
        passage.locator.get("page_end"),
        passage.locator.get("heading_path") or [],
    )
    number = _("Passage %(ordinal)d") % {"ordinal": passage.ordinal}
    return PART_SEPARATOR.join([number, place] if place else [number])


def place_in_document(
    page_start: int | None, page_end: int | None, heading_path: Sequence[str]
) -> str:
    """The pages and the headings, where there are any; empty when there are neither. The gap
    report writes a quoted passage's place with it too."""
    parts = [_pages(page_start, page_end), HEADING_SEPARATOR.join(heading_path)]
    return PART_SEPARATOR.join(part for part in parts if part)


def _pages(start: int | None, end: int | None) -> str:
    if start is None:
        return ""
    if end is None or end == start:
        return _("p. %(page)d") % {"page": start}
    return _("pp. %(start)d\N{EN DASH}%(end)d") % {"start": start, "end": end}
