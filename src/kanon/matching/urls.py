from django.urls import path

from kanon.matching import views

app_name = "matching"

RUN = "<uuid:run_id>/"
REQUIREMENT = RUN + "requirements/<str:key>/"

urlpatterns = [
    path("", views.RunListView.as_view(), name="runs"),
    path("start/", views.StartRunView.as_view(), name="start"),
    path(
        "documents/<uuid:document_id>/embed-again/",
        views.RetryEmbeddingView.as_view(),
        name="retry-embedding",
    ),
    path(RUN, views.RunView.as_view(), name="run"),
    path(REQUIREMENT, views.RequirementView.as_view(), name="requirement"),
    path(REQUIREMENT + "review/", views.ReviewFragmentView.as_view(), name="review"),
    path(
        REQUIREMENT + "reject-remaining/",
        views.RejectRemainingView.as_view(),
        name="reject-remaining",
    ),
    path(REQUIREMENT + "add/", views.AddPassageView.as_view(), name="add-passage"),
    path(RUN + "proposals/<int:proposal_id>/decide/", views.DecideView.as_view(), name="decide"),
    path(
        RUN + "proposals/<int:proposal_id>/rationale/",
        views.RationaleView.as_view(),
        name="rationale",
    ),
    path(RUN + "proposals/<int:proposal_id>/explain/", views.ExplainView.as_view(), name="explain"),
]
