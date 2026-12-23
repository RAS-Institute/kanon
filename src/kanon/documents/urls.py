from django.urls import path

from kanon.documents import views

app_name = "documents"

urlpatterns = [
    path("", views.DocumentListView.as_view(), name="list"),
    path("upload/", views.UploadDocumentsView.as_view(), name="upload"),
    path("<uuid:document_id>/", views.DocumentDetailView.as_view(), name="detail"),
    path(
        "<uuid:document_id>/ingestion/",
        views.DocumentIngestionView.as_view(),
        name="ingestion",
    ),
    path("<uuid:document_id>/retry/", views.RetryIngestionView.as_view(), name="retry"),
    path("<uuid:document_id>/download/", views.DownloadDocumentView.as_view(), name="download"),
    path("<uuid:document_id>/delete/", views.DeleteDocumentView.as_view(), name="delete"),
]
