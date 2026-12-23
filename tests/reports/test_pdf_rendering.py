"""The PDF of a gap report as the worker's work: queued with the report, written once, kept in the
media root, served only when it is ready, and asked for again by a person when it is not."""

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest
from django.db import DatabaseError, transaction
from django.test import Client
from django.urls import reverse
from procrastinate.contrib.django.models import ProcrastinateJob
from pydantic import ValidationError

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.permissions import Role, Scope
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.documents import storage
from kanon.documents.errors import StoredFileMissingError
from kanon.reports import services
from kanon.reports.errors import PdfFailedError, PdfPendingError, ReportRenderingError
from kanon.reports.exporters.pdf import PdfExporter
from kanon.reports.exporters.registry import ReportFormat, exporter_for
from kanon.reports.models import GapReport, PdfRendering, RenderingState
from kanon.reports.schema import GapReportSnapshot
from kanon.reports.selectors import pdf_of_report, reports_of_organisation
from kanon.reports.services import RENDER_PDF_TASK, ask_for_pdf, export, render_pdf
from kanon.reports.tasks import render_pdf_job
from tests.factories import logged_in_member, make_member
from tests.matching.test_assess import INVENTORY, member_organisation
from tests.reports.test_exporters import (
    api_url,
    bearer,
    download_url,
    reports_url,
    reviewed_report,
    snapshot_of,
)
from tests.worker import queued_jobs

ASK_AGAIN = "Ask for the PDF again"

pytestmark = pytest.mark.usefixtures("fake_models")


def ask_url(report: GapReport) -> str:
    return reverse("reports:ask-for-pdf", args=[report.public_id])


def rendering_of(report: GapReport) -> PdfRendering:
    return PdfRendering.objects.for_organisation(report.organisation).get(report=report)


def pdfs_in(media_root: Path) -> list[Path]:
    """The PDFs stored; the documents the run read are in the media root too."""
    return [
        path
        for path in media_root.rglob("*")
        if path.is_file() and path.read_bytes().startswith(b"%PDF")
    ]


def run_job(job: ProcrastinateJob) -> None:
    """Run the job in this process, as the worker would."""
    render_pdf_job(**job.args)


def broken_exporter(_exporter: PdfExporter, _snapshot: GapReportSnapshot) -> bytes:
    raise ReportRenderingError


def fail_the_rendering(report: GapReport, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as patch, pytest.raises(ReportRenderingError):
        patch.setattr(PdfExporter, "render", broken_exporter)
        render_pdf_job(report.pk, report.organisation_id)


def test_a_generated_report_has_a_pending_pdf_and_one_job_that_writes_it(
    tmp_path: Path, media_root: Path
) -> None:
    report = reviewed_report(tmp_path)
    (job,) = queued_jobs(RENDER_PDF_TASK)

    assert rendering_of(report).state == RenderingState.PENDING
    assert job.args == {"report_id": report.pk, "organisation_id": report.organisation_id}
    run_job(job)

    (written,) = pdfs_in(media_root)
    assert rendering_of(report).state == RenderingState.READY
    assert written.name == rendering_of(report).storage_name
    assert written.read_bytes() == exporter_for(ReportFormat.PDF).render(snapshot_of(report))


def test_a_report_that_is_not_stored_leaves_no_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = reviewed_report(tmp_path)

    def refuse(**_fields: object) -> None:
        raise DatabaseError

    monkeypatch.setattr(PdfRendering.objects, "create", refuse, raising=False)
    with pytest.raises(DatabaseError):
        services.generate(report.run, report.generated_by)

    assert list(reports_of_organisation(report.organisation)) == [report]
    assert len(queued_jobs(RENDER_PDF_TASK)) == 1


def test_the_job_run_twice_writes_one_file(tmp_path: Path, media_root: Path) -> None:
    report = reviewed_report(tmp_path)
    (job,) = queued_jobs(RENDER_PDF_TASK)

    run_job(job)
    first = rendering_of(report).storage_name
    run_job(job)

    assert rendering_of(report).storage_name == first
    assert [path.name for path in pdfs_in(media_root)] == [first]


def test_a_job_that_finishes_after_another_drops_its_own_file(
    tmp_path: Path, media_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = reviewed_report(tmp_path)
    render = PdfExporter.render

    def overtaken(exporter: PdfExporter, snapshot: GapReportSnapshot) -> bytes:
        monkeypatch.setattr(PdfExporter, "render", render)
        render_pdf(report.pk, report.organisation_id)
        return render(exporter, snapshot)

    monkeypatch.setattr(PdfExporter, "render", overtaken)
    render_pdf(report.pk, report.organisation_id)

    assert [path.name for path in pdfs_in(media_root)] == [rendering_of(report).storage_name]


def test_a_failed_rendering_says_so_and_a_person_asks_for_it_again(
    client: Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = reviewed_report(tmp_path)
    logged_in_member(client, report.organisation, Role.REVIEWER)
    fail_the_rendering(report, monkeypatch)

    failed = rendering_of(report)
    page = client.get(reports_url(report.run)).content.decode()
    asked = client.post(ask_url(report), follow=True)

    assert failed.state == RenderingState.FAILED
    assert "a fault in Kanon itself" in failed.failure_reason
    assert "PDF not prepared." in page
    assert "a fault in Kanon itself" in page
    assert download_url(report, "pdf") not in page
    assert ASK_AGAIN in page
    assert "The PDF is being prepared." in asked.content.decode()
    assert rendering_of(report).state == RenderingState.PENDING
    render_pdf(report.pk, report.organisation_id)
    assert download_url(report, "pdf") in client.get(reports_url(report.run)).content.decode()


def test_a_snapshot_the_job_cannot_read_fails_with_none_of_its_text_in_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = reviewed_report(tmp_path)
    stored = pdf_of_report(report.pk, report.organisation_id)
    assert stored is not None
    stored.report.snapshot = {"requirements": INVENTORY}
    monkeypatch.setattr(services, "pdf_of_report", lambda *_ids: stored)

    # The worker logs the error (docs/ARCHITECTURE.md section 8: no passage text in a log).
    with pytest.raises(ValidationError) as raised:
        render_pdf_job(report.pk, report.organisation_id)

    assert INVENTORY[:20] not in str(raised.value)
    assert rendering_of(report).state == RenderingState.FAILED


def test_a_fault_after_the_pdf_was_written_leaves_it_ready(tmp_path: Path) -> None:
    report = reviewed_report(tmp_path)
    render_pdf(report.pk, report.organisation_id)

    services.record_pdf_failure(report.pk, report.organisation_id)

    assert rendering_of(report).state == RenderingState.READY


def test_asking_for_a_pdf_that_is_ready_changes_nothing(tmp_path: Path) -> None:
    report = reviewed_report(tmp_path)
    render_pdf(report.pk, report.organisation_id)
    before = rendering_of(report).storage_name

    ask_for_pdf(report, report.generated_by)

    assert rendering_of(report).storage_name == before
    assert len(queued_jobs(RENDER_PDF_TASK)) == 1


def test_a_viewer_downloads_the_pdf_and_may_not_ask_for_it_again(
    client: Client, tmp_path: Path
) -> None:
    report = reviewed_report(tmp_path)
    viewer = logged_in_member(client, report.organisation, Role.VIEWER)

    pending = client.get(reports_url(report.run)).content.decode()

    assert "PDF being prepared." in pending
    assert ASK_AGAIN not in pending
    assert client.post(ask_url(report)).status_code == 403
    with pytest.raises(CapabilityRequiredError):
        ask_for_pdf(report, viewer)
    render_pdf(report.pk, report.organisation_id)
    downloaded = client.get(download_url(report, "pdf"))
    assert downloaded.status_code == 200
    assert downloaded["Content-Disposition"].startswith("attachment;")
    assert downloaded.content.startswith(b"%PDF")


def test_before_the_pdf_is_ready_the_page_says_so_and_the_api_answers_409(
    client: Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = reviewed_report(tmp_path)
    logged_in_member(client, report.organisation, Role.VIEWER)
    headers = bearer(report, Scope.REPORTS_READ)

    def from_the_api() -> tuple[int, str, str]:
        response = client.get(api_url(report), {"format": "pdf"}, headers=headers)
        error = response.json()["error"]
        return response.status_code, error["code"], error["message"]

    pending_page = client.get(download_url(report, "pdf"), follow=True)
    pending = from_the_api()
    fail_the_rendering(report, monkeypatch)
    failed_page = client.get(download_url(report, "pdf"), follow=True)
    failed = from_the_api()

    assert pending_page.redirect_chain == [(reports_url(report.run), 302)]
    assert "still being prepared" in str(next(iter(pending_page.context["messages"])))
    assert pending[:2] == (409, "pdf_pending")
    assert "a fault in Kanon itself" in str(next(iter(failed_page.context["messages"])))
    assert failed[:2] == (409, "pdf_failed")
    assert "a fault in Kanon itself" in failed[2]
    assert client.get(download_url(report, "json")).status_code == 200


ALTERED = b"%PDF altered"


def remove_file(path: Path) -> None:
    path.unlink()


def alter_file(path: Path) -> None:
    path.write_bytes(ALTERED)


@pytest.mark.parametrize(
    ("damage", "found"),
    [
        (remove_file, {"file": "missing"}),
        (alter_file, {"stored_sha256": hashlib.sha256(ALTERED).hexdigest()}),
    ],
)
def test_a_refused_download_of_a_damaged_pdf_leaves_one_audit_event(
    client: Client,
    tmp_path: Path,
    media_root: Path,
    damage: Callable[[Path], None],
    found: dict[str, str],
) -> None:
    report = reviewed_report(tmp_path)
    render_pdf(report.pk, report.organisation_id)
    recorded = rendering_of(report).sha256
    (written,) = pdfs_in(media_root)
    damage(written)
    viewer = logged_in_member(client, report.organisation, Role.VIEWER)

    client.get(download_url(report, "pdf"))
    client.get(download_url(report, "pdf"))  # failed by now: nothing more to record

    (event,) = AuditEvent.objects.filter(action=actions.GAP_REPORT_PDF_DAMAGED)
    assert event.data == {"sha256": recorded, **found}
    assert event.target_id == str(report.pk)
    assert (event.actor, event.organisation) == (viewer, report.organisation)


@pytest.mark.parametrize("damage", [remove_file, alter_file])
def test_a_file_that_is_gone_or_altered_is_not_served_and_can_be_asked_for_again(
    tmp_path: Path, media_root: Path, damage: Callable[[Path], None]
) -> None:
    report = reviewed_report(tmp_path)
    render_pdf(report.pk, report.organisation_id)
    (written,) = pdfs_in(media_root)
    damage(written)
    stored = reports_of_organisation(report.organisation).get()

    with pytest.raises(PdfFailedError, match="missing or altered"):
        export(stored, ReportFormat.PDF, report.generated_by)

    assert rendering_of(report).state == RenderingState.FAILED
    assert pdfs_in(media_root) == []
    ask_for_pdf(report, report.generated_by)
    with pytest.raises(PdfPendingError):
        export(
            reports_of_organisation(report.organisation).get(),
            ReportFormat.PDF,
            report.generated_by,
        )


def test_a_member_of_one_organisation_neither_gets_nor_asks_for_anothers_pdf(
    client: Client, tmp_path: Path, media_root: Path
) -> None:
    report = reviewed_report(tmp_path)
    other, _ = member_organisation()
    stranger = make_member(other, Role.OWNER)
    logged_in_member(client, other, Role.OWNER)

    render_pdf_job(report.pk, other.pk)
    services.record_pdf_failure(report.pk, other.pk)

    assert rendering_of(report).state == RenderingState.PENDING
    assert pdfs_in(media_root) == []
    assert client.post(ask_url(report)).status_code == 404
    with pytest.raises(CapabilityRequiredError):
        ask_for_pdf(report, stranger)
    render_pdf(report.pk, report.organisation_id)
    assert client.get(download_url(report, "pdf")).status_code == 404
    with pytest.raises(CapabilityRequiredError):
        export(report, ReportFormat.PDF, stranger)
    with pytest.raises(StoredFileMissingError):
        storage.open_stored(other, rendering_of(report).storage_name)


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"state": "unknown"}, "state_valid"),
        ({"state": "failed"}, "reason_only_when_failed"),
        ({"failure_reason": "why"}, "reason_only_when_failed"),
        ({"state": "ready"}, "file_only_when_ready"),
        ({"storage_name": "0" * 32, "sha256": "0" * 64}, "file_only_when_ready"),
        ({"state": "ready", "storage_name": "../x", "sha256": "0" * 64}, "file_only_when_ready"),
    ],
)
def test_the_database_refuses_a_state_that_does_not_agree_with_its_fields(
    tmp_path: Path, changes: dict[str, str], constraint: str
) -> None:
    report = reviewed_report(tmp_path)
    rendering = PdfRendering.objects.for_organisation(report.organisation)

    with pytest.raises(DatabaseError, match=constraint), transaction.atomic():
        rendering.update(**changes)
