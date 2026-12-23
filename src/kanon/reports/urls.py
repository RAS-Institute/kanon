from django.urls import path

from kanon.reports import views

app_name = "reports"

RUN = "runs/<uuid:run_id>/"

urlpatterns = [
    path(RUN, views.RunReportsView.as_view(), name="run"),
    path(RUN + "generate/", views.GenerateReportView.as_view(), name="generate"),
    path("<uuid:report_id>/ask-for-pdf/", views.AskForPdfView.as_view(), name="ask-for-pdf"),
    path(
        "<uuid:report_id>/<str:report_format>/",
        views.DownloadReportView.as_view(),
        name="download",
    ),
]
