from django.contrib.auth import views as auth_views
from django.urls import path

from kanon.accounts import views

app_name = "accounts"

urlpatterns = [
    path(
        "login/",
        auth_views.LoginView.as_view(
            template_name="accounts/login.html", redirect_authenticated_user=True
        ),
        name="login",
    ),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/", views.ChangeOwnPasswordView.as_view(), name="password"),
    path("organisations/", views.OrganisationPickerView.as_view(), name="organisations"),
    path(
        "organisations/new/",
        views.CreateOrganisationView.as_view(),
        name="create-organisation",
    ),
    path(
        "organisations/<uuid:organisation_id>/switch/",
        views.SwitchOrganisationView.as_view(),
        name="switch-organisation",
    ),
    path("members/", views.MemberListView.as_view(), name="members"),
    path("members/add/", views.AddMemberView.as_view(), name="add-member"),
    path(
        "members/<uuid:membership_id>/role/",
        views.ChangeRoleView.as_view(),
        name="change-role",
    ),
    path(
        "members/<uuid:membership_id>/remove/",
        views.RemoveMemberView.as_view(),
        name="remove-member",
    ),
    path("lockouts/", views.LockoutListView.as_view(), name="lockouts"),
    path("lockouts/lift/", views.LiftLockoutView.as_view(), name="lift-lockout"),
    path("tokens/", views.ApiTokenListView.as_view(), name="tokens"),
    path("tokens/new/", views.CreateApiTokenView.as_view(), name="create-token"),
    path(
        "tokens/<uuid:token_id>/revoke/",
        views.RevokeApiTokenView.as_view(),
        name="revoke-token",
    ),
]
