"""The audit log: one row per state change, never updated or deleted."""

from django.conf import settings
from django.db import models

from kanon.audit.origins import Origin


class AuditEvent(models.Model):
    """Who did what to which record, and when.

    Rows are append-only: migrations 0002 and 0003 install PostgreSQL triggers that refuse every
    `UPDATE`, `DELETE` and `TRUNCATE` of this table, so neither a bug nor a shell session can
    rewrite the history through ordinary SQL. For the same reason the foreign keys are
    `PROTECT`: deleting a user or an organisation that appears in the log would need the log to
    change, and is refused.

    `actor` and `origin` together say who started the event; `kanon.audit.origins` states the
    rule for reading them.

    What remains open: the application's database role owns the table, so it can still
    `ALTER TABLE ... DISABLE TRIGGER` or drop the table. Closing that needs a separate runtime
    role that does not own the table, which is a deployment decision.
    """

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+"
    )
    organisation = models.ForeignKey(
        "accounts.Organisation", on_delete=models.PROTECT, null=True, related_name="+"
    )
    action = models.CharField(max_length=64)
    target_type = models.CharField(max_length=100)
    target_id = models.CharField(max_length=64)
    data = models.JSONField(default=dict)
    # Null only on events written before this field existed: the log cannot be updated to fill
    # them in, and what started them cannot be told now. `record` always sets it.
    origin = models.CharField(  # noqa: DJ001 -- None means recorded before origins (see above)
        max_length=8, choices=Origin.choices, null=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("id",)
        constraints = (
            models.CheckConstraint(
                condition=models.Q(origin__in=Origin.values) | models.Q(origin__isnull=True),
                name="audit_auditevent_origin_valid",
            ),
        )

    def __str__(self) -> str:
        return f"{self.action} {self.target_type}:{self.target_id}"
