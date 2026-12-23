"""Users, organisations and the memberships that give a user a role in an organisation."""

import uuid
from typing import ClassVar

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import PermissionsMixin
from django.contrib.postgres.fields import ArrayField
from django.db import models
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _

from kanon.accounts.managers import UserManager
from kanon.accounts.permissions import Role, Scope


class User(AbstractBaseUser, PermissionsMixin):
    """A person who logs in with an email address. Created by staff; there is no sign-up."""

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    email = models.EmailField(_("email address"), unique=True)
    name = models.CharField(_("name"), max_length=200, blank=True)
    is_active = models.BooleanField(_("active"), default=True)
    is_staff = models.BooleanField(
        _("staff"), default=False, help_text=_("Can log in to the Django admin.")
    )
    is_validator = models.BooleanField(
        _("validator"),
        default=False,
        help_text=_("Can sign off catalogue records and national provisions."),
    )

    objects: ClassVar[UserManager] = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    class Meta:
        ordering = ("email",)
        constraints = (
            # One mailbox, one account: `UserManager.with_email` finds a user by this same rule.
            models.UniqueConstraint(
                Lower("email"),
                name="accounts_user_email_unique_ignoring_case",
                violation_error_message=_("A user with this email address already exists."),
            ),
        )

    def __str__(self) -> str:
        return self.email

    @property
    def shown_name(self) -> str:
        """Who a record says did something. The name is optional; the address, which identifies
        the user, stands in for a missing one."""
        return self.name or self.email


class Organisation(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(_("name"), max_length=200)
    slug = models.SlugField(_("slug"), max_length=100, unique=True)
    is_evaluation = models.BooleanField(
        _("evaluation organisation"),
        default=False,
        help_text=_("Holds gold sets and evaluation runs, not a real organisation's documents."),
    )

    class Meta:
        ordering = ("name", "id")

    def __str__(self) -> str:
        return self.name


class Membership(models.Model):
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="memberships")
    organisation = models.ForeignKey(
        Organisation, on_delete=models.CASCADE, related_name="memberships"
    )
    role = models.CharField(_("role"), max_length=20, choices=Role.choices)

    class Meta:
        ordering = ("organisation_id", "user__email", "id")
        constraints = (
            models.UniqueConstraint(
                fields=("user", "organisation"), name="accounts_membership_unique_user"
            ),
            models.CheckConstraint(
                condition=models.Q(role__in=Role.values), name="accounts_membership_role_valid"
            ),
        )

    def __str__(self) -> str:
        return f"{self.user} ({self.role}) in {self.organisation}"


class ApiToken(models.Model):
    """A bearer token for the JSON API, created by its user and shown to them once.

    Only the SHA-256 of the token is stored (`kanon.accounts.tokens`): the token is 256 random
    bits, so a slow password hash would add nothing, and a database copy reveals no usable
    token. Revocation sets `revoked_at`, which nothing clears; the row is kept so the audit log
    can point at it.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="api_tokens")
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        help_text=_("When set, the token acts only in this organisation."),
    )
    name = models.CharField(_("name"), max_length=100)
    token_hash = models.CharField(max_length=64, unique=True, editable=False)
    scopes = ArrayField(models.CharField(max_length=32, choices=Scope.choices))
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, editable=False)
    revoked_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        ordering = ("user_id", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(scopes__contained_by=Scope.values, scopes__len__gt=0),
                name="accounts_apitoken_scopes_valid",
            ),
        )

    def __str__(self) -> str:
        return self.name
