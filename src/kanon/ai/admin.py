"""A read-only view of model providers and profiles for staff.

Changes go through `kanon.ai.services`, which check the base URL and the residency policy and
record an audit event; an admin form would do none of that, so the admin cannot add, change or
delete. The encrypted API key is not an editable field, so no admin page shows it.
"""

from django.contrib import admin

from kanon.ai.models import ModelProfile, Provider
from kanon.web.django_bases import ReadOnlyModelAdmin


@admin.register(Provider)
class ProviderAdmin(ReadOnlyModelAdmin[Provider]):
    list_display = ("name", "adapter_kind", "base_url", "region", "is_enabled")


@admin.register(ModelProfile)
class ModelProfileAdmin(ReadOnlyModelAdmin[ModelProfile]):
    list_display = ("model_name", "role", "provider", "is_active")
    list_filter = ("role", "is_active")
