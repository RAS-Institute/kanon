"""A read-only view of the audit log for staff."""

from django.contrib import admin

from kanon.audit.models import AuditEvent
from kanon.web.django_bases import ReadOnlyModelAdmin


@admin.register(AuditEvent)
class AuditEventAdmin(ReadOnlyModelAdmin[AuditEvent]):
    """Staff can list and open events; nobody can add, change or delete one here. The database
    refuses changes as well (see `AuditEvent`). The origin is listed and filtered on, because
    an event with no actor reads differently by origin (`kanon.audit.origins`): the operator at
    the command line, or the system."""

    list_display = ("id", "created_at", "action", "actor", "origin", "organisation", "target_type")
    list_filter = ("action", "origin", "target_type")
    search_fields = ("action", "target_type", "target_id")
