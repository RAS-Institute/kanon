"""Read queries over organisations, memberships and API tokens, shared by views, middleware and
mixins."""

from collections.abc import Iterable

from django.db.models import Count, Q, QuerySet

from kanon.accounts.errors import UnknownOrganisationError
from kanon.accounts.models import ApiToken, Membership, Organisation, User
from kanon.accounts.permissions import Role


def organisation_with_slug(slug: str) -> Organisation:
    """The organisation with this slug; raises `UnknownOrganisationError` when there is none."""
    organisation = Organisation.objects.filter(slug=slug).first()
    if organisation is None:
        raise UnknownOrganisationError(slug)
    return organisation


def memberships_of_user(user: User) -> QuerySet[Membership]:
    """The organisations a user may switch to, with the role held in each."""
    return Membership.objects.filter(user=user).select_related("organisation")


def members_of_organisation(organisation: Organisation) -> QuerySet[Membership]:
    """Every membership of one organisation. Look up a member by `public_id` on this queryset,
    so that another organisation's identifier finds nothing (docs/ARCHITECTURE.md section 5)."""
    return Membership.objects.filter(organisation=organisation).select_related("user")


def membership_in(user: User, organisation_id: int) -> Membership | None:
    """The user's membership of the organisation, role included, or None when the user is not
    a member. The one query for "is this user a member, and in what role": the middleware,
    the services' capability check and API token use all ask here. It does not look at
    `user.is_active`; each caller refuses an inactive user itself."""
    return (
        Membership.objects.filter(user=user, organisation_id=organisation_id)
        .select_related("organisation")
        .first()
    )


def organisations_of_user(user: User) -> QuerySet[Organisation]:
    """The organisations the user is a member of, in any role."""
    return Organisation.objects.filter(memberships__user=user)


def organisations_only_owned_by(users: Iterable[User]) -> QuerySet[Organisation]:
    """The organisations whose every active owner is one of the users, which `delete_user`
    refuses to leave without one when it deletes them all. The users are taken as one group:
    two co-owners deleted together leave their organisation with none, though each of them
    alone would not. For showing the refusal before it is made; the service checks again under
    lock. In primary-key order."""
    user_ids = [user.pk for user in users]
    active_owner = Q(memberships__role=Role.OWNER, memberships__user__is_active=True)
    owned = Organisation.objects.filter(active_owner, memberships__user_id__in=user_ids)
    other_owner = active_owner & ~Q(memberships__user_id__in=user_ids)
    return (
        Organisation.objects.filter(pk__in=owned)
        .annotate(other_active_owners=Count("memberships", filter=other_owner))
        .filter(other_active_owners=0)
        .order_by("pk")
    )


def tokens_of_user(user: User) -> QuerySet[ApiToken]:
    """The user's own API tokens, revoked ones included. Look up a token by `public_id` on this
    queryset, so that another user's token is a 404."""
    return ApiToken.objects.filter(user=user).select_related("organisation")
