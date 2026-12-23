"""How the gap report's templates write a value of the snapshot."""

from django import template

from kanon.documents.templatetags.passages import place_in_document
from kanon.matching.coverage import CoverageStatus
from kanon.matching.models import COVERAGE_STATUS_WORDING
from kanon.reports.schema import PassageLocator
from kanon.web.safe import markdown_inline, markdown_link, markdown_quote

register = template.Library()

register.filter("markdown", markdown_inline)
register.filter("markdown_link", markdown_link)
register.filter("markdown_quote", markdown_quote)


@register.filter
def passage_place(locator: PassageLocator) -> str:
    """The pages and headings of a quoted passage; empty when its document has neither."""
    return place_in_document(locator.page_start, locator.page_end, locator.heading_path)


@register.filter
def status_label(status: CoverageStatus) -> str:
    """A coverage status in words, as the run's page words it."""
    return str(COVERAGE_STATUS_WORDING[status].label)
