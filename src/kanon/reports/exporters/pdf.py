"""The report as a PDF: the HTML template laid out by WeasyPrint with `print.css`, in the fonts
bundled with Kanon and no other. Django's autoescaping keeps the snapshot's untrusted text inert
in the HTML.
"""

import os
from pathlib import Path
from typing import Any, Final, override

from django.template.loader import render_to_string
from weasyprint import CSS, HTML  # type: ignore[import-untyped]  # ships no annotations
from weasyprint.text.fonts import FontConfiguration  # type: ignore[import-untyped]  # likewise
from weasyprint.urls import (  # type: ignore[import-untyped]  # likewise
    FatalURLFetchingError,
    URLFetcher,
    URLFetcherResponse,
)

from kanon.matching.models import COVERAGE_STATUS_WORDING
from kanon.reports.errors import ReportRenderingError
from kanon.reports.exporters.glyphs import MARKER, MissingCharacters
from kanon.reports.schema import GapReportSnapshot

_REPORTS: Final = Path(__file__).resolve().parents[1]
STYLESHEET: Final = _REPORTS / "print.css"
# The only files a rendering may read, by the URL `print.css` gives them.
BUNDLED_FONTS: Final = {
    font.as_uri(): font
    for font in (
        _REPORTS / "fonts" / "DejaVuSansCondensed.ttf",
        _REPORTS / "fonts" / "DejaVuSansCondensed-Bold.ttf",
    )
}
# Fontconfig, through which WeasyPrint finds fonts, reads this file in place of the machine's own
# configuration. Even for a character a bundled font has, such as an emoji, it would otherwise
# prefer some fonts of the machine.
NO_SYSTEM_FONTS: Final = _REPORTS / "fonts" / "fonts.conf"


class BundledFontFetcher(URLFetcher):  # type: ignore[misc]  # the base class is unannotated
    """Hands WeasyPrint the bundled fonts and refuses every other address, remote or local, so that
    rendering a report opens no connection (docs/ARCHITECTURE.md constraint 10) and reads no other
    file of the server.

    An error is fatal to the rendering (`fail_on_errors`). WeasyPrint's default is to log it and
    go on with whatever font the machine has, which would be a silent fallback."""

    def __init__(self) -> None:
        super().__init__(fail_on_errors=True)

    @override
    def fetch(self, url: str, headers: Any = None) -> URLFetcherResponse:
        return URLFetcherResponse(url, BUNDLED_FONTS[url].read_bytes())


class PdfExporter:
    media_type: Final = "application/pdf"
    extension: Final = "pdf"

    def render(self, snapshot: GapReportSnapshot) -> bytes:
        try:
            return _laid_out(_page_source(snapshot))
        # The first is a BaseException, which Django would not answer with its error page.
        except (FatalURLFetchingError, OSError) as error:
            raise ReportRenderingError(str(error)) from error


def _page_source(snapshot: GapReportSnapshot) -> str:
    """The HTML of the report, holding only characters the bundled fonts can show."""
    missing = MissingCharacters(BUNDLED_FONTS.values())
    shown = missing.in_value(snapshot.model_dump(mode="json"))
    return render_to_string(
        "reports/gap_report.html",
        {
            "report": GapReportSnapshot.model_validate(shown),
            "statuses": COVERAGE_STATUS_WORDING.values(),
            "marker": MARKER if missing.found else None,
        },
    )


def _laid_out(html: str) -> bytes:
    fetcher = BundledFontFetcher()
    # Read each time a font configuration is made; nothing else in Kanon uses fontconfig.
    os.environ["FONTCONFIG_FILE"] = str(NO_SYSTEM_FONTS)
    fonts = FontConfiguration()
    stylesheet = CSS(filename=STYLESHEET, url_fetcher=fetcher, font_config=fonts)
    pdf: bytes = HTML(string=html, url_fetcher=fetcher).write_pdf(
        stylesheets=[stylesheet], font_config=fonts, pdf_tags=True
    )
    return pdf
