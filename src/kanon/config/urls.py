"""Root URL configuration: each app contributes its own `urls` module."""

from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from kanon.config.api import api

urlpatterns = [
    path("", include("kanon.web.urls")),
    path("accounts/", include("kanon.accounts.urls")),
    path("documents/", include("kanon.documents.urls")),
    path("models/", include("kanon.ai.urls")),
    path("catalogue/", include("kanon.catalogue.urls")),
    path("runs/", include("kanon.matching.urls")),
    path("reports/", include("kanon.reports.urls")),
    path("evaluation/", include("kanon.evaluation.urls")),
    # The admin's own page checks the current password itself, past `authenticate()` and so past
    # the login throttle, and records no audit event. Kanon's page takes its place.
    path("admin/password_change/", RedirectView.as_view(pattern_name="accounts:password")),
    path("admin/", admin.site.urls),
    path("api/v1/", api.urls),
]
