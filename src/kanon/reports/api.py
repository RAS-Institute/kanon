"""The report route of the JSON API: download an issued gap report."""

from typing import Annotated
from uuid import UUID

from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404
from ninja import Query, Router

from kanon.accounts.permissions import Scope
from kanon.api.auth import require_scope
from kanon.api.errors import ApiError, ScopeRequiredError
from kanon.reports.errors import PdfFailedError, PdfPendingError
from kanon.reports.exporters.registry import ReportFormat
from kanon.reports.responses import as_attachment
from kanon.reports.selectors import reports_of_organisation
from kanon.reports.services import export

router = Router(tags=["reports"])


@router.get(
    "/{uuid:public_id}",
    summary="Download a gap report as JSON (schemas/gap-report-1.json), Markdown or PDF",
    description=(
        "The PDF is written after the report is generated. Until then `format=pdf` answers 409 "
        "with the code `pdf_pending`: ask again later. The code `pdf_failed` means it could not "
        "be written: a person asks for it again on the run's reports page."
    ),
)
def download_report(
    request: HttpRequest,
    public_id: UUID,
    report_format: Annotated[ReportFormat, Query(alias="format")] = ReportFormat.JSON,
) -> HttpResponse:
    identity = require_scope(request, Scope.REPORTS_READ)
    # Only a token bound to an organisation may carry the scope (`SCOPE_HOLDERS`), so this
    # refuses nothing more; it tells the type checker.
    if identity.organisation is None:
        raise ScopeRequiredError(Scope.REPORTS_READ)
    report = get_object_or_404(reports_of_organisation(identity.organisation), public_id=public_id)
    try:
        return as_attachment(export(report, report_format, identity.user))
    except PdfPendingError as error:
        raise ApiError(409, "pdf_pending", str(error)) from error
    except PdfFailedError as error:
        raise ApiError(409, "pdf_failed", str(error)) from error
