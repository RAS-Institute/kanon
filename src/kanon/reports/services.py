"""`generate`: issue a gap report of an assessment run. `export`: an issued
report as a file.

Markdown and JSON are rendered in the request. The PDF is laid out by the worker and its file
kept, because that takes longer than a request may:
`generate` queues it, `render_pdf` writes it, `ask_for_pdf` queues it again. The file is derived
from the stored snapshot alone, so writing it again loses nothing.
"""

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, NoReturn

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _
from procrastinate.contrib.django import app
from procrastinate.exceptions import AlreadyEnqueued

from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.documents import storage
from kanon.documents.errors import StoredFileMissingError
from kanon.matching.models import AssessmentRun
from kanon.matching.selectors import run_documents
from kanon.matching.services.decide import lock_ready_run
from kanon.reports.builder import SnapshotBuilder
from kanon.reports.errors import PdfFailedError, PdfPendingError
from kanon.reports.exporters.registry import ReportFormat, exporter_for
from kanon.reports.models import GapReport, PdfRendering, RenderingState
from kanon.reports.schema import SCHEMA_VERSION, GapReportSnapshot
from kanon.reports.selectors import pdf_of_report
from kanon_catalogue.hashing import exact_hash

# The name the worker knows the job by; `kanon.reports.tasks` registers it. A stored job carries
# its name, so it is not renamed while jobs may be queued.
RENDER_PDF_TASK: Final = "reports.render_pdf"


def generate(run: AssessmentRun, actor: User) -> GapReport:
    """Store a new report of the run as it stands now; earlier reports stay as they are.

    Refused unless the actor may decide in the organisation and the run is ready: issuing a report
    is a reviewer's act, while a viewer downloads those issued.

    The report is never corrected, so its queries must see one state of the run. The run's lock,
    which every review action takes, holds back decisions and a new ranking; the lock on its
    documents holds back a deletion, which would take proposals and decisions away between two
    queries."""
    organisation = run.organisation
    require_capability(actor, organisation, Capability.DECIDE)
    with transaction.atomic():
        ready = lock_ready_run(run)
        documents = list(run_documents(ready).select_for_update(no_key=True))
        snapshot = SnapshotBuilder(ready, documents, timezone.now()).build().model_dump(mode="json")
        report = GapReport.objects.create(
            organisation=organisation,
            run=ready,
            snapshot=snapshot,
            snapshot_sha256=exact_hash(snapshot),
            schema_version=SCHEMA_VERSION,
            generated_by=actor,
        )
        audit.record(
            actor,
            actions.GAP_REPORT_GENERATED,
            report,
            {"run_id": ready.pk, "snapshot_sha256": report.snapshot_sha256},
            organisation,
        )
        PdfRendering.objects.create(organisation=organisation, report=report)
        _queue_pdf(report)
    return report


def _queue_pdf(report: GapReport) -> None:
    """Queue the report's PDF; call inside the transaction that needs it. At most one job of a
    report waits. There is no lock on running: a job left behind by a worker that died would
    hold it, and a person's next request would then never run."""
    lock = f"{RENDER_PDF_TASK}:{report.pk}"
    try:
        # The savepoint keeps a refused insert from aborting the transaction around it.
        with transaction.atomic():
            app.configure_task(RENDER_PDF_TASK, allow_unknown=False, queueing_lock=lock).defer(
                report_id=report.pk, organisation_id=report.organisation_id
            )
    except AlreadyEnqueued:
        return


def ask_for_pdf(report: GapReport, actor: User) -> None:
    """Queue the report's PDF again, at a person's request, while it is not ready: it failed, or
    its job may have died without a word. Nothing changes when it is ready.

    Refused unless the actor may decide in the organisation, as for issuing the report."""
    require_capability(actor, report.organisation, Capability.DECIDE)
    with transaction.atomic():
        rendering = _locked_unless_ready(report.pk, report.organisation_id)
        if rendering is None:
            return
        _set_state(rendering, RenderingState.PENDING)
        _queue_pdf(report)


def render_pdf(report_id: int, organisation_id: int) -> None:
    """Write the report's PDF from its stored snapshot and set its rendering `ready`.

    For the job, which names the report and its organisation by id: a report that is not the
    organisation's has nothing to write, and neither has one whose PDF is ready, so a job run
    twice writes one file. Two jobs running at once both lay it out; the second to finish
    finds it ready and drops its own file."""
    rendering = pdf_of_report(report_id, organisation_id)
    if rendering is None or rendering.state == RenderingState.READY:
        return
    organisation = rendering.organisation
    snapshot = GapReportSnapshot.model_validate(rendering.report.snapshot)
    stored = storage.store(organisation, [exporter_for(ReportFormat.PDF).render(snapshot)])
    kept = False
    try:
        with transaction.atomic():
            unfinished = _locked_unless_ready(report_id, organisation_id)
            if unfinished is not None:
                unfinished.storage_name, unfinished.sha256 = stored.storage_name, stored.sha256
                _set_state(unfinished, RenderingState.READY)
        kept = unfinished is not None
    finally:
        if not kept:
            storage.remove(organisation, stored.storage_name)


def record_pdf_failure(report_id: int, organisation_id: int) -> None:
    """Mark the report's PDF `failed` after a fault in Kanon, unless another job has written it
    since; the details are in the worker's log."""
    reason = _(
        "Kanon could not prepare this PDF because of a fault in Kanon itself. Ask for it again; "
        "if it fails again, ask your administrator, who can find the details in the worker's log."
    )
    with transaction.atomic():
        rendering = _locked_unless_ready(report_id, organisation_id)
        if rendering is not None:
            _set_state(rendering, RenderingState.FAILED, reason)


def _locked_unless_ready(report_id: int, organisation_id: int) -> PdfRendering | None:
    return (
        PdfRendering.objects.for_organisation_id(organisation_id)
        .select_for_update()
        .filter(report_id=report_id)
        .exclude(state=RenderingState.READY)
        .first()
    )


def _set_state(rendering: PdfRendering, state: RenderingState, reason: str = "") -> None:
    rendering.state = state
    rendering.failure_reason = reason
    rendering.save(update_fields=["state", "failure_reason", "storage_name", "sha256"])


@dataclass(frozen=True)
class ExportedReport:
    """A report as a file to download."""

    file_name: str
    media_type: str
    content: bytes


def export(report: GapReport, report_format: str, actor: User) -> ExportedReport:
    """The report in one of the formats of `kanon.reports.exporters.registry`, rendered from the
    stored snapshot: here, or for the PDF by the worker, whose file is read; `PdfPendingError` or
    `PdfFailedError` says why there is none. Refused unless the actor may export the
    organisation's reports."""
    require_capability(actor, report.organisation, Capability.EXPORT)
    exporter = exporter_for(report_format)
    if report_format == ReportFormat.PDF:
        content = _stored_pdf(report, actor)
    else:
        content = exporter.render(GapReportSnapshot.model_validate(report.snapshot))
    return ExportedReport(
        file_name=f"gap-report-{report.public_id}.{exporter.extension}",
        media_type=exporter.media_type,
        content=content,
    )


def _stored_pdf(report: GapReport, actor: User) -> bytes:
    rendering = report.pdf
    if rendering.state == RenderingState.PENDING:
        raise PdfPendingError
    if rendering.state == RenderingState.FAILED:
        raise PdfFailedError(rendering.failure_reason)
    try:
        with storage.open_stored(report.organisation, rendering.storage_name) as stream:
            content = stream.read()
    except StoredFileMissingError:
        _refuse_damaged(rendering, {"file": "missing"}, actor)
    stored_sha256 = hashlib.sha256(content).hexdigest()
    if stored_sha256 != rendering.sha256:
        _refuse_damaged(rendering, {"stored_sha256": stored_sha256}, actor)
    return content


def _refuse_damaged(damaged: PdfRendering, found: Mapping[str, str], actor: User) -> NoReturn:
    """Refuse the download, once what was `found` in place of the recorded file is committed."""
    reason = _("The file of this PDF was missing or altered in storage. Ask for it again.")
    _discard_file(damaged, reason, found, actor)
    raise PdfFailedError(reason)


def _discard_file(
    damaged: PdfRendering, reason: str, found: Mapping[str, str], actor: User
) -> None:
    """Mark a ready PDF whose file is gone or altered `failed`, so that a person can ask for it
    again. Unlike an uploaded file's, its loss loses no record; the audit event is the only
    trace of the damage once the file is deleted. A PDF written again since it was read
    has another file, and is left as it is, with no event."""
    with transaction.atomic():
        rendering = (
            PdfRendering.objects.for_organisation_id(damaged.organisation_id)
            .select_for_update()
            .filter(pk=damaged.pk, storage_name=damaged.storage_name)
            .first()
        )
        if rendering is None:
            return
        audit.record(
            actor,
            actions.GAP_REPORT_PDF_DAMAGED,
            damaged.report,
            {"sha256": rendering.sha256, **found},
            damaged.organisation,
        )
        rendering.storage_name = rendering.sha256 = ""
        _set_state(rendering, RenderingState.FAILED, reason)
    storage.remove(damaged.organisation, damaged.storage_name)
