"""The gap reports of an assessment run: the list, the action that issues one, the download of an
issued report in each format, and the action that asks for its PDF again.

Runs and reports are looked up by `public_id` on the organisation's own queryset, so another
organisation's identifier is a 404 (docs/ARCHITECTURE.md section 5). `kanon.reports.services` checks
the acting user's capability again.
"""

from typing import Any
from uuid import UUID

from django.contrib import messages
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from kanon.accounts.permissions import Capability, role_has_capability
from kanon.matching.errors import MatchingError
from kanon.matching.models import AssessmentRun, RunState
from kanon.matching.selectors import runs_of_organisation
from kanon.reports.errors import PdfFailedError, PdfPendingError, UnknownFormatError
from kanon.reports.exporters.registry import ReportFormat
from kanon.reports.responses import as_attachment
from kanon.reports.selectors import reports_of_organisation
from kanon.reports.services import ask_for_pdf, export, generate
from kanon.web.mixins import RoleRequiredMixin


class ReportedRunMixin(RoleRequiredMixin):
    def run(self, run_id: UUID) -> AssessmentRun:
        """A run of the current organisation; another organisation's is a 404."""
        return get_object_or_404(runs_of_organisation(self.organisation), public_id=run_id)


class RunReportsView(ReportedRunMixin, TemplateView):
    capability = Capability.READ
    template_name = "reports/run.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context = super().get_context_data(**kwargs)
        run = self.run(kwargs["run_id"])
        context["run"] = run
        # A snapshot is a whole report; the table shows none of it.
        reports = reports_of_organisation(self.organisation).filter(run=run).defer("snapshot")
        context["reports"] = reports
        # Rendered when asked for; the PDF is there only once the worker has written it.
        context["formats"] = [ReportFormat.MARKDOWN, ReportFormat.JSON]
        context["can_export"] = role_has_capability(self.role, Capability.EXPORT)
        context["can_decide"] = role_has_capability(self.role, Capability.DECIDE)
        context["can_generate"] = context["can_decide"] and run.state == RunState.READY
        return context


class GenerateReportView(ReportedRunMixin, View):
    capability = Capability.DECIDE

    def post(self, request: HttpRequest, run_id: UUID) -> HttpResponseRedirect:
        run = self.run(run_id)
        try:
            generate(run, self.user)
        except MatchingError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, _("Generated a gap report. Its PDF is being prepared."))
        return redirect("reports:run", run.public_id)


class DownloadReportView(RoleRequiredMixin, View):
    capability = Capability.EXPORT

    def get(self, request: HttpRequest, report_id: UUID, report_format: str) -> HttpResponse:
        report = get_object_or_404(reports_of_organisation(self.organisation), public_id=report_id)
        try:
            return as_attachment(export(report, report_format, self.user))
        except UnknownFormatError as error:
            raise Http404(str(error)) from error
        except (PdfPendingError, PdfFailedError) as error:
            messages.error(request, str(error))
            return redirect("reports:run", report.run.public_id)


class AskForPdfView(RoleRequiredMixin, View):
    """Ask for a report's PDF again while it is not ready; then the list."""

    capability = Capability.DECIDE

    def post(self, request: HttpRequest, report_id: UUID) -> HttpResponseRedirect:
        report = get_object_or_404(reports_of_organisation(self.organisation), public_id=report_id)
        ask_for_pdf(report, self.user)
        messages.success(request, _("The PDF is being prepared. Reload this page to see it."))
        return redirect("reports:run", report.run.public_id)
