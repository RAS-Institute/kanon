"""Use cases for users, organisations and their members.

Every service checks the acting user's right to act itself, so that a caller other than a view (a
task, an API handler, a test, a shell) cannot skip the check (docs/ARCHITECTURE.md section 10), and
records one audit event in the same transaction as the change it makes, and one more for each API
token the change revokes.
"""

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Self

from django.conf import settings
from django.contrib.auth import authenticate
from django.contrib.auth.models import Group, Permission
from django.contrib.auth.password_validation import validate_password
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils import timezone
from django.utils.translation import gettext as _

from kanon.accounts.errors import (
    AlreadyMemberError,
    CapabilityRequiredError,
    EmailInUseError,
    LastOwnerError,
    NotMemberError,
    NotTokenOwnerError,
    StaffRequiredError,
    SuperuserRequiredError,
    UnknownUserError,
    WeakPasswordError,
    WrongPasswordError,
)
from kanon.accounts.models import ApiToken, Membership, Organisation, User
from kanon.accounts.permissions import (
    Capability,
    Role,
    is_active_staff,
    is_active_superuser,
    role_has_capability,
)
from kanon.accounts.selectors import membership_in, organisation_with_slug
from kanon.audit import actions
from kanon.audit import services as audit
from kanon.audit.origins import is_operator


def require_capability(actor: User, organisation: Organisation, capability: Capability) -> None:
    """Raise unless the actor is an active member of the organisation whose role grants the
    capability. A deactivated user holds no capability, as `_require_staff` holds them to be
    no staff and `_refuse_if_last_owner` no owner: a task or other caller that passes a stored
    user cannot act for one."""
    membership = _active_membership(actor, organisation)
    role = None if membership is None else Role(membership.role)
    if not role_has_capability(role, capability):
        raise CapabilityRequiredError(capability)


def require_membership(actor: User, organisation: Organisation) -> None:
    """Raise unless the actor is an active member of the organisation, in any role."""
    if _active_membership(actor, organisation) is None:
        raise NotMemberError


def _active_membership(actor: User, organisation: Organisation) -> Membership | None:
    return membership_in(actor, organisation.pk) if actor.is_active else None


def is_staff_or_operator(actor: User | None) -> bool:
    """Whether the actor may act as staff on what organisations share: active staff
    (`kanon.accounts.permissions.is_active_staff`), or the operator at the server's command
    line (`kanon.audit.origins.is_operator`). The only statement of this rule: the services of
    `accounts` and `ai` ask here, and each raises its own refusal. It is not in `permissions`
    because `web` imports that module and may reach no part of `audit`."""
    return is_operator(actor) or (actor is not None and is_active_staff(actor))


def _require_staff(actor: User | None, refusal: str) -> None:
    """Raise unless the actor is active staff or the operator at the server
    (`is_staff_or_operator`). No actor from any other origin is
    nobody, and is refused."""
    if not is_staff_or_operator(actor):
        raise StaffRequiredError(refusal)


def _require_superuser(actor: User | None, refusal: str) -> None:
    """Raise unless the actor is an active superuser or the operator at the server, as
    `_require_staff` defines them.

    Every change to a user account needs a superuser: its access
    flags, groups and own permissions, its password and email address, creating and deleting it.
    Any one of them is a way to superuser for staff who could make it: set a superuser's
    password and log in as them, or grant themselves every permission. Staff who are not
    superusers keep the organisation-level services (`create_organisation`,
    `set_organisation_evaluation`, `assign_owner`)."""
    if not (is_operator(actor) or (actor is not None and is_active_superuser(actor))):
        raise SuperuserRequiredError(refusal)


@dataclass(frozen=True)
class UserFlags:
    """The flags that decide what a user may reach. Each change to one is audited."""

    is_active: bool = True
    is_staff: bool = False
    is_validator: bool = False
    is_superuser: bool = False

    @classmethod
    def of(cls, user: User) -> Self:
        """The user's flags as stored: a copy for the audit event, not a reading of any rule
        (the rules are stated in `kanon.accounts.permissions`)."""
        return cls(
            is_active=user.is_active,
            is_staff=user.is_staff,
            is_validator=user.is_validator,
            is_superuser=user.is_superuser,
        )


class TokenRevocation(StrEnum):
    """What ended an API token, as its audit event says. Stored: never renamed once released."""

    BY_HOLDER = "by_holder"
    BY_SUPERUSER = "by_superuser"
    USER_DEACTIVATED = "user_deactivated"
    PASSWORD_RESET = "password_reset"  # noqa: S105 -- a reason, not a secret
    MEMBERSHIP_REMOVED = "membership_removed"
    ALL_ACCESS_ENDED = "all_access_ended"


def create_user(
    actor: User | None, *, email: str, name: str, password: str | None, flags: UserFlags
) -> User:
    """Create a user; superuser only (there is no sign-up). A password of None leaves the
    account unable to log in until a superuser sets one. The audit event holds the flags, never
    the password or its hash."""
    _require_superuser(actor, _("Only a superuser can create a user."))
    email = User.objects.normalize_email(email)
    require_email_free(email)
    if password is not None:
        _refuse_weak_password(password, User(email=email, name=name))
    with transaction.atomic():
        user = User.objects.create_user(email, password, name=name, **asdict(flags))
        audit.record(
            actor,
            actions.USER_CREATED,
            user,
            {"user": str(user.public_id), "flags": asdict(flags)},
            None,
        )
    return user


def require_email_free(email: str, *, ignoring: User | None = None) -> None:
    """Raise `EmailInUseError` if a user other than `ignoring` has this address in any letter
    case. `create_user` and `change_user_email` check here; `manage.py createuser` asks first,
    before it prompts for a password. The database's unique constraint is the last word."""
    others = User.objects.with_email(email)
    if ignoring is not None:
        others = others.exclude(pk=ignoring.pk)
    if others.exists():
        raise EmailInUseError(email)


def _refuse_weak_password(password: str, user: User) -> None:
    """Raise unless the password passes every validator; some compare it with the user's own
    attributes, so `user` carries the email and name it will have."""
    try:
        validate_password(password, user)
    except ValidationError as error:
        raise WeakPasswordError(error.messages) from error


def set_user_flags(actor: User, user: User, flags: UserFlags) -> User:
    """Give the user these flags; superuser only. Records one event listing each flag that
    changed, and none when nothing did. Deactivating the user revokes all their API tokens."""
    _require_superuser(actor, _("Only a superuser can change a user's access."))
    with transaction.atomic():
        stored = User.objects.select_for_update().get(pk=user.pk)
        before, after = asdict(UserFlags.of(stored)), asdict(flags)
        changes = {
            name: {"from": before[name], "to": value}
            for name, value in after.items()
            if before[name] != value
        }
        if changes:
            User.objects.filter(pk=stored.pk).update(**{name: after[name] for name in changes})
            audit.record(
                actor,
                actions.USER_FLAGS_CHANGED,
                stored,
                {"user": str(stored.public_id), "changes": changes},
                None,
            )
        if "is_active" in changes and not flags.is_active:
            _revoke(actor, stored.api_tokens.all(), TokenRevocation.USER_DEACTIVATED)
    stored.refresh_from_db()
    return stored


def change_user_email(actor: User, user: User, email: str) -> User:
    """Give the user a new email address, which is also their login; superuser only. The event
    names the user by public identifier and holds neither address (personal data). None is
    recorded when the address is unchanged."""
    _require_superuser(actor, _("Only a superuser can change a user's email address."))
    email = User.objects.normalize_email(email)
    with transaction.atomic():
        stored = User.objects.select_for_update().get(pk=user.pk)
        if stored.email != email:
            require_email_free(email, ignoring=stored)
            stored.email = email
            stored.save(update_fields=["email"])
            audit.record(
                actor, actions.USER_EMAIL_CHANGED, stored, {"user": str(stored.public_id)}, None
            )
    return stored


def set_user_password(actor: User | None, user: User, password: str | None) -> User:
    """Give the user a new password, or with None take away password login; for a superuser, in
    the admin, or the operator, with `manage.py changepassword`. The event says only whether the
    user can now log in with a password, never the password or its hash. `user` itself is
    updated, so that the admin can keep the session of a superuser who set their own password
    here. Any other user changes their own with `change_own_password`.

    Revokes all the user's API tokens: a superuser resets a password to take an account back,
    and a token issued by whoever held it would outlive the reset."""
    _require_superuser(actor, _("Only a superuser can set a user's password."))
    if password is None:
        user.set_unusable_password()
    else:
        _refuse_weak_password(password, user)
        user.set_password(password)
    with transaction.atomic():
        _save_password(actor, user)
        _revoke(actor, user.api_tokens.all(), TokenRevocation.PASSWORD_RESET)
    return user


def change_own_password(
    request: HttpRequest, user: User, current_password: str, new_password: str
) -> User:
    """Give the user the new password they chose, once they have given their current one: the
    one password change that needs no superuser. Refused for a user who cannot log in.

    The current password is checked by Django's `authenticate()`, with the request it was given in,
    as a login is: a wrong one is a failed login (`user_login_failed`), which the login throttle
    counts, so the page is no unthrottled way to guess the password.

    Records the same event as `set_user_password`, with the user as the actor, and never the
    passwords or the hash. `user` itself is updated, so that the caller can keep the session
    from which the password was changed (`update_session_auth_hash`)."""
    if authenticate(request, username=user.email, password=current_password) != user:
        raise WrongPasswordError
    _refuse_weak_password(new_password, user)
    user.set_password(new_password)
    return _save_password(user, user)


def fix_session_end(request: HttpRequest, **_kwargs: object) -> None:
    """At a login, set the moment its session ends. Without it, Django counts the time from the
    last change to the session, and whoever holds a stolen one could keep it alive for ever by
    changing organisation now and then. Connected to `user_logged_in`."""
    request.session.set_expiry(timedelta(seconds=settings.SESSION_COOKIE_AGE))


def _save_password(actor: User | None, user: User) -> User:
    """Save the password just set on `user`, with its event. The event says only whether the
    user can now log in with a password, never the password or its hash."""
    with transaction.atomic():
        user.save(update_fields=["password"])
        audit.record(
            actor,
            actions.USER_PASSWORD_CHANGED,
            user,
            {"user": str(user.public_id), "usable": user.has_usable_password()},
            None,
        )
    return user


def revoke_token(actor: User, token: ApiToken) -> None:
    """Revoke one of the actor's own tokens. Revoking a revoked token changes nothing. A
    superuser revokes anyone's with `revoke_any_tokens`."""
    if token.user_id != actor.pk:
        raise NotTokenOwnerError
    _revoke(actor, ApiToken.objects.filter(pk=token.pk), TokenRevocation.BY_HOLDER)


def revoke_any_tokens(actor: User, tokens: QuerySet[ApiToken]) -> int:
    """Revoke tokens of any user; superuser only. A user revokes their
    own with `revoke_token`. Returns how many were revoked."""
    _require_superuser(actor, _("Only a superuser can revoke another user's API token."))
    return _revoke(actor, tokens, TokenRevocation.BY_SUPERUSER)


def end_all_access(actor: User | None) -> tuple[int, int]:
    """Revoke every API token and end every session, together or not at all; for a superuser or
    the operator (`manage.py endaccess`, which a restore runs). Returns how many of each. Each
    token has its event, as for every revocation; a session has none, as at a logout."""
    _require_superuser(actor, _("Only a superuser can end everyone's access."))
    with transaction.atomic():
        revoked = _revoke(actor, ApiToken.objects.all(), TokenRevocation.ALL_ACCESS_ENDED)
        ended, _by_model = Session.objects.all().delete()
    return revoked, ended


def _revoke(actor: User | None, tokens: QuerySet[ApiToken], reason: TokenRevocation) -> int:
    """Revoke those of the tokens that are not revoked yet, for good: nothing clears
    `revoked_at`. One event for each token says whose it was and why it ended; returns how many
    were revoked. The service that calls it has checked that the actor may do this."""
    with transaction.atomic():
        live = list(
            tokens.filter(revoked_at__isnull=True)
            .select_for_update(of=("self",))
            .select_related("user", "organisation")
            .order_by("pk")
        )
        for token in live:
            ApiToken.objects.filter(pk=token.pk).update(revoked_at=timezone.now())
            audit.record(
                actor,
                actions.API_TOKEN_REVOKED,
                token,
                {"user": str(token.user.public_id), "reason": reason.value},
                token.organisation,
            )
    return len(live)


def set_user_groups(actor: User, user: User, groups: Iterable[Group]) -> None:
    """Make these the user's groups; superuser only. A group grants its permissions, so the event
    lists each group added and removed by name; none is recorded when nothing changed."""
    _require_superuser(actor, _("Only a superuser can change a user's access."))
    chosen = {group.name: group for group in groups}
    with transaction.atomic():
        stored = User.objects.select_for_update().get(pk=user.pk)
        held = {group.name for group in stored.groups.all()}
        stored.groups.set(chosen.values())
        _record_grants(actor, stored, actions.USER_GROUPS_CHANGED, held, set(chosen))


def set_user_permissions(actor: User, user: User, permissions: Iterable[Permission]) -> None:
    """Make these the user's own permissions; superuser only. The event lists each permission added
    and removed as `app_label.codename`; none is recorded when nothing changed."""
    _require_superuser(actor, _("Only a superuser can change a user's access."))
    chosen = {_permission_name(permission): permission for permission in permissions}
    with transaction.atomic():
        stored = User.objects.select_for_update().get(pk=user.pk)
        held = _permission_names(stored.user_permissions.all())
        stored.user_permissions.set(chosen.values())
        _record_grants(actor, stored, actions.USER_PERMISSIONS_CHANGED, held, set(chosen))


def _permission_name(permission: Permission) -> str:
    return f"{permission.content_type.app_label}.{permission.codename}"


def _record_grants(actor: User, user: User, action: str, held: set[str], chosen: set[str]) -> None:
    """Record what `action` added to and removed from the user's grants, sorted so that the
    same change gives the same event; nothing when they are the same."""
    if held != chosen:
        audit.record(
            actor,
            action,
            user,
            {
                "user": str(user.public_id),
                "added": sorted(chosen - held),
                "removed": sorted(held - chosen),
            },
            None,
        )


def save_group(actor: User, group: Group, permissions: Iterable[Permission]) -> Group:
    """Save a new group, or an existing group's new name, and make these its permissions;
    superuser only. A group grants its permissions to every member, so a change to one
    is a way to superuser, as a change to a user is.

    Records one event naming the group, with each permission added and removed (and the old
    name, when it changed); none when an existing group is saved unchanged."""
    _require_superuser(actor, _("Only a superuser can change a group."))
    chosen = {_permission_name(permission): permission for permission in permissions}
    with transaction.atomic():
        before = None if group.pk is None else Group.objects.select_for_update().get(pk=group.pk)
        held = set() if before is None else _permission_names(before.permissions.all())
        group.save()
        group.permissions.set(chosen.values())
        data: dict[str, object] = {
            "group": group.name,
            "added": sorted(set(chosen) - held),
            "removed": sorted(held - set(chosen)),
        }
        if before is None:
            audit.record(actor, actions.GROUP_CREATED, group, data, None)
        elif before.name != group.name or held != set(chosen):
            if before.name != group.name:
                data["renamed_from"] = before.name
            audit.record(actor, actions.GROUP_CHANGED, group, data, None)
    return group


def delete_group(actor: User, group: Group) -> None:
    """Delete a group, which takes its permissions from every member; superuser only.
    The event names the group and the permissions it held."""
    _require_superuser(actor, _("Only a superuser can delete a group."))
    with transaction.atomic():
        stored = Group.objects.select_for_update().get(pk=group.pk)
        # Recorded before the delete, which clears the instance's primary key.
        audit.record(
            actor,
            actions.GROUP_DELETED,
            stored,
            {"group": stored.name, "removed": sorted(_permission_names(stored.permissions.all()))},
            None,
        )
        stored.delete()


def _permission_names(permissions: QuerySet[Permission]) -> set[str]:
    return {
        _permission_name(permission) for permission in permissions.select_related("content_type")
    }


def delete_user(actor: User, user: User) -> None:
    """Delete a user; superuser only. Each membership is removed first with its own event, and the
    deletion is refused while the user is the last active owner of an organisation, so that no
    organisation is left without one (deactivate the user with `set_user_flags` instead, or
    give the organisation another owner first). The user's API tokens go with the user."""
    _require_superuser(actor, _("Only a superuser can delete a user."))
    with transaction.atomic():
        memberships = (
            Membership.objects.select_for_update(of=("self",))
            .filter(user_id=user.pk)
            .select_related("user", "organisation")
            .order_by("pk")
        )
        for membership in memberships:
            _remove_membership(actor, membership)
        # Recorded before the delete, which clears the instance's primary key.
        audit.record(actor, actions.USER_DELETED, user, {"user": str(user.public_id)}, None)
        user.delete()


def create_organisation(actor: User, *, name: str, slug: str) -> Organisation:
    """Create an organisation with the acting staff user as its first owner.

    An organisation is never without an active owner: it is created with one, `change_role` and
    `remove_member` refuse to take away the last, and when the last is deactivated staff give it
    another with `assign_owner`.
    """
    _require_staff(actor, _("Only staff can create an organisation."))
    with transaction.atomic():
        organisation = Organisation.objects.create(name=name, slug=slug)
        Membership.objects.create(user=actor, organisation=organisation, role=Role.OWNER)
        audit.record(actor, actions.ORGANISATION_CREATED, organisation, {}, organisation)
    return organisation


def set_organisation_evaluation(
    actor: User, organisation: Organisation, *, is_evaluation: bool
) -> Organisation:
    """Flag the organisation as holding evaluation data, or clear the flag; staff only.

    The flag decides who may hold `evaluation:run`, so changing it turns tokens on or off:
    each change is recorded, and none when the flag already has the value.
    """
    _require_staff(actor, _("Only staff can change whether an organisation is for evaluation."))
    with transaction.atomic():
        stored = Organisation.objects.select_for_update().get(pk=organisation.pk)
        if stored.is_evaluation != is_evaluation:
            stored.is_evaluation = is_evaluation
            stored.save(update_fields=["is_evaluation"])
            audit.record(
                actor,
                actions.ORGANISATION_EVALUATION_CHANGED,
                stored,
                {"is_evaluation": is_evaluation},
                stored,
            )
    return stored


def add_member(actor: User, organisation: Organisation, *, email: str, role: Role) -> Membership:
    """Give an existing user a role in the organisation. Users are created by a superuser only."""
    require_capability(actor, organisation, Capability.MANAGE_MEMBERS)
    user = _active_user_with_email(email)
    with transaction.atomic():
        if Membership.objects.filter(user=user, organisation=organisation).exists():
            raise AlreadyMemberError
        membership = Membership.objects.create(user=user, organisation=organisation, role=role)
        audit.record(
            actor, actions.MEMBER_ADDED, membership, _member_data(membership), organisation
        )
    return membership


def change_role(actor: User, membership: Membership, role: Role) -> Membership:
    require_capability(actor, membership.organisation, Capability.MANAGE_MEMBERS)
    with transaction.atomic():
        if role != Role.OWNER:
            _refuse_if_last_owner(membership)
        previous_role = membership.role
        membership.role = role
        membership.save(update_fields=["role"])
        audit.record(
            actor,
            actions.MEMBER_ROLE_CHANGED,
            membership,
            _member_data(membership) | {"previous_role": previous_role},
            membership.organisation,
        )
    return membership


def remove_member(actor: User, membership: Membership) -> None:
    require_capability(actor, membership.organisation, Capability.MANAGE_MEMBERS)
    with transaction.atomic():
        _remove_membership(actor, membership)


def _remove_membership(actor: User, membership: Membership) -> None:
    """Delete the membership and record it, unless it is the organisation's last active owner,
    and revoke the API tokens the user bound to the organisation. Call inside a transaction."""
    _refuse_if_last_owner(membership)
    # The lock `create_token` takes too, so that no token is issued on this membership once its
    # tokens have been looked up.
    user = User.objects.select_for_update().get(pk=membership.user_id)
    # Recorded before the delete, which clears the instance's primary key.
    audit.record(
        actor, actions.MEMBER_REMOVED, membership, _member_data(membership), membership.organisation
    )
    _revoke(
        actor,
        user.api_tokens.filter(organisation_id=membership.organisation_id),
        TokenRevocation.MEMBERSHIP_REMOVED,
    )
    membership.delete()


def assign_owner(actor: User | None, *, organisation_slug: str, email: str) -> Membership:
    """Make an active user an owner of the organisation, adding them as a member if need be;
    staff only. The way back in for an organisation whose owners have all been deactivated,
    which no member can repair (`manage.py addowner`). A user who is an owner already is left
    as they are, and no event is recorded."""
    _require_staff(actor, _("Only staff can assign an owner."))
    organisation = organisation_with_slug(organisation_slug)
    user = _active_user_with_email(email)
    with transaction.atomic():
        membership, created = Membership.objects.select_for_update().get_or_create(
            user=user, organisation=organisation, defaults={"role": Role.OWNER}
        )
        previous_role = None if created else membership.role
        if previous_role != Role.OWNER:
            membership.role = Role.OWNER
            membership.save(update_fields=["role"])
            audit.record(
                actor,
                actions.OWNER_ASSIGNED,
                membership,
                _member_data(membership) | {"previous_role": previous_role},
                organisation,
            )
    return membership


def _active_user_with_email(email: str) -> User:
    user = User.objects.with_email(email).filter(is_active=True).first()
    if user is None:
        raise UnknownUserError
    return user


def _member_data(membership: Membership) -> dict[str, object]:
    """What an audit event says about a membership: whose it is, by public identifier rather
    than email address, and the role it holds."""
    return {"user": str(membership.user.public_id), "role": str(membership.role)}


def _refuse_if_last_owner(membership: Membership) -> None:
    """Raise if the membership is the organisation's only active owner. Call inside a
    transaction.

    An owner whose user is deactivated cannot log in, so cannot manage members: counting them
    would let the last owner who can step down. The owner rows are locked (and only they, not
    the users joined in) so that two owners removing each other at the same moment cannot both
    succeed and leave the organisation with none.
    """
    owner_ids = set(
        Membership.objects.select_for_update(of=("self",))
        .filter(organisation_id=membership.organisation_id, role=Role.OWNER, user__is_active=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    if owner_ids == {membership.pk}:
        raise LastOwnerError
