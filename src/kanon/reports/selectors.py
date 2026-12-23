"""Read queries over issued reports."""

from kanon.accounts.models import Organisation
from kanon.accounts.scoping import OrganisationScopedQuerySet
from kanon.reports.models import GapReport, PdfRendering


def reports_of_organisation(organisation: Organisation) -> OrganisationScopedQuerySet[GapReport]:
    """The organisation's reports, newest first, each with the state of its PDF. Look up a report
    by `public_id`, or a run's reports by `run`, on this queryset, so that another organisation's
    identifier finds nothing (docs/ARCHITECTURE.md section 5)."""
    return (
        GapReport.objects.for_organisation(organisation)
        .select_related("generated_by", "pdf")
        .order_by("-id")
    )


def pdf_of_report(report_id: int, organisation_id: int) -> PdfRendering | None:
    """The PDF rendering of a report named by id, for the job; None when the report is not the
    organisation's."""
    return (
        PdfRendering.objects.for_organisation_id(organisation_id)
        .select_related("organisation", "report")
        .filter(report_id=report_id)
        .first()
    )
