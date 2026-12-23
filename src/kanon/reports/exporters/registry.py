"""The exporter of each format: a literal table and a lookup that fails closed."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from django.db import models
from django.utils.translation import gettext_lazy as _

from kanon.reports.errors import UnknownFormatError
from kanon.reports.exporters.json import JsonExporter
from kanon.reports.exporters.markdown import MarkdownExporter
from kanon.reports.exporters.pdf import PdfExporter
from kanon.reports.exporters.protocol import Exporter


class ReportFormat(models.TextChoices):
    """The formats, as the download addresses and the API's `format` parameter name them."""

    MARKDOWN = "md", _("Markdown")
    PDF = "pdf", _("PDF")
    JSON = "json", _("JSON")


_EXPORTERS: Final[Mapping[str, Exporter]] = MappingProxyType(
    {
        ReportFormat.MARKDOWN: MarkdownExporter(),
        ReportFormat.PDF: PdfExporter(),
        ReportFormat.JSON: JsonExporter(),
    }
)


def exporter_for(report_format: str) -> Exporter:
    try:
        return _EXPORTERS[report_format]
    except KeyError:
        raise UnknownFormatError(report_format) from None
