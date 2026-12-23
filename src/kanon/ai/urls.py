from django.urls import path

from kanon.ai import views

app_name = "ai"

urlpatterns = [
    path("", views.StatusView.as_view(), name="status"),
    path("providers/", views.ProviderListView.as_view(), name="providers"),
    path("providers/add/", views.AddProviderView.as_view(), name="add-provider"),
    path(
        "providers/<uuid:provider_id>/edit/",
        views.EditProviderView.as_view(),
        name="edit-provider",
    ),
    path(
        "providers/<uuid:provider_id>/region/",
        views.AttestRegionView.as_view(),
        name="attest-region",
    ),
    path(
        "providers/<uuid:provider_id>/enable/",
        views.EnableProviderView.as_view(),
        name="enable-provider",
    ),
    path(
        "providers/<uuid:provider_id>/disable/",
        views.DisableProviderView.as_view(),
        name="disable-provider",
    ),
    path("profiles/", views.ModelProfileListView.as_view(), name="profiles"),
    path("profiles/add/", views.AddModelProfileView.as_view(), name="add-profile"),
    path(
        "profiles/<uuid:profile_id>/test/",
        views.ConnectionTestView.as_view(),
        name="test-connection",
    ),
    path(
        "profiles/<uuid:profile_id>/activate/",
        views.ActivateModelProfileView.as_view(),
        name="activate-profile",
    ),
    path(
        "profiles/<uuid:profile_id>/deactivate/",
        views.DeactivateModelProfileView.as_view(),
        name="deactivate-profile",
    ),
]
