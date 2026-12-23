"""The user manager: users log in with their email address and have no username."""

from typing import TYPE_CHECKING, Any

from django.contrib.auth.base_user import BaseUserManager
from django.db import connections
from django.db.models import QuerySet, Value
from django.db.models.functions import Lower

if TYPE_CHECKING:
    from kanon.accounts.models import User


class UserManager(BaseUserManager["User"]):
    def with_email(self, email: str) -> QuerySet["User"]:
        """The users whose address is `email` in any letter case: the one statement of how an
        address typed by a person finds an account. It matches as the database's unique
        constraint on `Lower("email")` compares, so it finds at most one user."""
        return self.alias(email_lower=Lower("email")).filter(
            email_lower=Lower(Value(email.strip()))
        )

    def folded(self, email: str) -> str:
        """The address as `with_email` compares it: two spellings find the same user, or would if
        there were one, exactly when this is the same for both. The database folds it, because
        Python's `lower()` differs from the database's on some letters (`İ`, for one)."""
        with connections[self.db].cursor() as cursor:
            cursor.execute("SELECT lower(%s::text)", [email.strip()])
            (folded,) = cursor.fetchone()
        return str(folded)

    def get_by_natural_key(self, username: str | None) -> "User":
        """The user who logs in with this address, whatever its letter case. Django's
        `ModelBackend` calls this at login."""
        return self.with_email(username or "").get()

    async def aget_by_natural_key(self, username: str | None) -> "User":
        """`get_by_natural_key` for Django's asynchronous login."""
        return await self.with_email(username or "").aget()

    def create_user(self, email: str, password: str | None, **extra_fields: Any) -> "User":
        """Create an active user; a password of None leaves the account unable to log in."""
        user = self.model(email=self.normalize_email(email), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user
