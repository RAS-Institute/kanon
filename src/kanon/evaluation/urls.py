from django.urls import path

from kanon.evaluation import views

app_name = "evaluation"

GOLD_SET = "gold-sets/<uuid:gold_set_id>/"
EVALUATIONS = GOLD_SET + "evaluations/"

urlpatterns = [
    path("gold-sets/", views.GoldSetListView.as_view(), name="gold-sets"),
    path("gold-sets/create/", views.CreateGoldSetView.as_view(), name="create"),
    path("gold-sets/import/", views.ImportGoldSetView.as_view(), name="import"),
    path(GOLD_SET, views.GoldSetView.as_view(), name="gold-set"),
    path(
        GOLD_SET + "requirements/<str:key>/documents/<uuid:document_id>/",
        views.LabelView.as_view(),
        name="label",
    ),
    path(GOLD_SET + "freeze/", views.FreezeView.as_view(), name="freeze"),
    path(GOLD_SET + "export/", views.ExportView.as_view(), name="export"),
    path(EVALUATIONS, views.EvaluationListView.as_view(), name="evaluations"),
    path(EVALUATIONS + "compare/", views.CompareView.as_view(), name="compare"),
    path(EVALUATIONS + "<uuid:run_id>/", views.EvaluationView.as_view(), name="evaluation"),
    path(EVALUATIONS + "<uuid:run_id>/floor/", views.FloorView.as_view(), name="floor"),
]
