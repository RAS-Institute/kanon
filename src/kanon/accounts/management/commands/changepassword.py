"""`manage.py changepassword`: Django's command of this name, in place of which it runs, with
the change made by `kanon.accounts.services.set_user_password`.

Django's saves the password itself, so the user's API tokens outlived the reset and the audit log
did not show it. The service is called with no actor and origin `cli`, the operator at the server
(`kanon.audit.origins`). The arguments, the prompts and the number of tries are Django's.
"""

import getpass
from typing import Any, Final, override

from django.contrib.auth.management.commands import changepassword
from django.core.management.base import CommandError

from kanon.accounts import services
from kanon.accounts.errors import WeakPasswordError
from kanon.accounts.models import User
from kanon.audit.origins import Origin, declared_origin

MAX_TRIES: Final = 3


def _ask(prompt: str) -> str:
    """What is typed, never shown; nothing typed ends the command, as in Django's."""
    typed = getpass.getpass(prompt)
    if not typed:
        raise CommandError("aborted")
    return typed


class Command(changepassword.Command):
    help = "Change a user's password, given their email address, and revoke their API tokens."

    @override
    def handle(self, *_args: Any, **options: Any) -> str:
        email = options["username"] or getpass.getuser()
        user = User.objects.with_email(email).first()
        if user is None:
            unknown = f"user '{email}' does not exist"
            raise CommandError(unknown)
        self.stdout.write(f"Changing password for user '{user}'")
        for _attempt in range(MAX_TRIES):
            password = _ask("Password: ")
            if password != _ask("Password (again): "):
                self.stdout.write("Passwords do not match. Please try again.")
                continue
            try:
                with declared_origin(Origin.CLI):
                    services.set_user_password(None, user, password)
            except WeakPasswordError as error:
                self.stderr.write(str(error))
                continue
            return f"Password changed successfully for user '{user}'"
        gave_up = f"Aborting password change for user '{user}' after {MAX_TRIES} attempts"
        raise CommandError(gave_up)
