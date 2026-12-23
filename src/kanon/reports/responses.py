"""An exported report as an HTTP response, the same from a page and from the API."""

from django.http import HttpResponse

from kanon.reports.services import ExportedReport


def as_attachment(exported: ExportedReport) -> HttpResponse:
    """Always an attachment: the browser saves the file and never renders it as a page of this
    site, because it quotes uploaded documents (docs/ARCHITECTURE.md section 10)."""
    return HttpResponse(
        exported.content,
        content_type=exported.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{exported.file_name}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
