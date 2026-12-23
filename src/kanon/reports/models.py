"""Gap reports as they were issued."""

import uuid

from django.conf import settings
from django.db import models
from django.utils.translation import gettext_lazy as _

from kanon.accounts.append_only import AppendOnly
from kanon.accounts.scoping import OrganisationScoped
from kanon.matching.models import AssessmentRun


class GapReport(OrganisationScoped, AppendOnly):
    """One gap report of an assessment run, as issued: `snapshot` is its whole content
    (`kanon.reports.schema`), and every export renders it and nothing else.

    `snapshot_sha256` is the hash of the snapshot's canonical JSON
    (`kanon_catalogue.hashing.exact_hash`), which can be computed again from the stored one.

    Immutable (docs/ARCHITECTURE.md constraint 7): a later state of the run is a new report. The
    model refuses to save an existing row or delete one, and migration 0001 installs a trigger that
    refuses `UPDATE` and `DELETE` for every client of the database.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    run = models.ForeignKey(AssessmentRun, on_delete=models.PROTECT, related_name="+")
    snapshot = models.JSONField()
    snapshot_sha256 = models.CharField(max_length=64)
    schema_version = models.PositiveIntegerField()
    generated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organisation_id", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(snapshot_sha256__regex=r"^[0-9a-f]{64}$"),
                name="reports_gapreport_sha256_hex",
            ),
        )

    def __str__(self) -> str:
        return f"report {self.public_id} of run {self.run_id}"


class RenderingState(models.TextChoices):
    PENDING = "pending", _("Being prepared")
    READY = "ready", _("Ready")
    FAILED = "failed", _("Not prepared")


class PdfRendering(OrganisationScoped):
    """The PDF of a gap report, written by the worker because laying out a long report takes
    longer than a request may. `pending` until the file is
    stored, then `ready` with its name in the media root (`kanon.documents.storage`) and its
    hash, or `failed` with a reason a user can read.

    One row per report, created with it. It is apart from the report because that never
    changes, and this does: the file is derived from the stored snapshot alone and can be
    written again.
    """

    report = models.OneToOneField(GapReport, on_delete=models.PROTECT, related_name="pdf")
    state = models.CharField(
        max_length=10, choices=RenderingState.choices, default=RenderingState.PENDING
    )
    storage_name = models.CharField(max_length=32, blank=True, editable=False)
    sha256 = models.CharField(max_length=64, blank=True)
    failure_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organisation_id", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(state__in=RenderingState.values),
                name="reports_pdfrendering_state_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(state=RenderingState.FAILED, failure_reason__gt="")
                | (~models.Q(state=RenderingState.FAILED) & models.Q(failure_reason="")),
                name="reports_pdfrendering_reason_only_when_failed",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    state=RenderingState.READY,
                    storage_name__regex=r"^[0-9a-f]{32}$",
                    sha256__regex=r"^[0-9a-f]{64}$",
                )
                | (~models.Q(state=RenderingState.READY) & models.Q(storage_name="", sha256="")),
                name="reports_pdfrendering_file_only_when_ready",
            ),
            models.UniqueConstraint(
                fields=("storage_name",),
                condition=~models.Q(storage_name=""),
                name="reports_pdfrendering_storage_name_unique",
            ),
        )

    def __str__(self) -> str:
        return f"PDF of report {self.report_id} ({self.state})"
