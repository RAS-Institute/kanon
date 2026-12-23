from django.urls import path

from kanon.catalogue import views

app_name = "catalogue"

VERSION = "<str:framework>/<str:version>/"
LAYER = VERSION + "layers/<str:member_state>/<str:layer>/"

urlpatterns = [
    path("", views.BrowseVersionListView.as_view(), name="browse"),
    path("browse/" + VERSION, views.BrowseVersionView.as_view(), name="browse-version"),
    path("validation/", views.ValidationVersionListView.as_view(), name="validation"),
    path(
        "validation/" + VERSION,
        views.ValidationVersionView.as_view(),
        name="validation-version",
    ),
    path(
        "validation/" + VERSION + "publish/",
        views.PublishCatalogueView.as_view(),
        name="publish-catalogue",
    ),
    path(
        "validation/" + LAYER + "publish/",
        views.PublishLayerView.as_view(),
        name="publish-layer",
    ),
    path(
        "validation/" + VERSION + "withdraw/",
        views.WithdrawCatalogueView.as_view(),
        name="withdraw-catalogue",
    ),
    path(
        "validation/" + LAYER + "withdraw/",
        views.WithdrawLayerView.as_view(),
        name="withdraw-layer",
    ),
    path(
        "validation/" + LAYER + "provisions/<str:key>/",
        views.ProvisionView.as_view(),
        name="provision",
    ),
    path(
        "validation/" + VERSION + "<slug:kind>/<str:key>/",
        views.CatalogueRecordView.as_view(),
        name="record",
    ),
]
