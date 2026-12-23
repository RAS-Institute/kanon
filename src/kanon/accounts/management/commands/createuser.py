"""`manage.py createuser`: staff create a user account from the command line.

There is no self-service sign-up; this command, `createsuperuser` and the Django admin are the ways
in, and all create the user through `kanon.accounts.services.create_user`, which records the event;
here with no actor and origin `cli`, the operator at the server (`kanon.audit.origins`).
The password is read from the terminal, never from an argument, so it stays out of the shell
history and the process list.
"""

from argparse import ArgumentParser
from getpass import getpass
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from kanon.accounts import services
from kanon.accounts.errors import AccountsError, PasswordsDifferError
from kanon.audit.origins import Origin, declared_origin


def read_password() -> str:
    """What is typed twice, never shown."""
    password = getpass("Password: ")
    if password != getpass("Password (again): "):
        raise PasswordsDifferError
    return password


class Command(BaseCommand):
    help = "Create a user who logs in with an email address and a password."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("email")
        parser.add_argument("--name", default="")
        parser.add_argument("--staff", action="store_true", help="Can log in to the Django admin.")
        parser.add_argument(
            "--validator",
            action="store_true",
            help="Can sign off catalogue records and national provisions.",
        )

    def handle(self, *_args: Any, **options: Any) -> None:
        try:
            # Asked before the password prompts, so that a taken address costs no typing;
            # create_user checks again.
            services.require_email_free(options["email"])
            password = read_password()
            with declared_origin(Origin.CLI):
                user = services.create_user(
                    None,
                    email=options["email"],
                    name=options["name"],
                    password=password,
                    flags=services.UserFlags(
                        is_staff=options["staff"], is_validator=options["validator"]
                    ),
                )
        except AccountsError as error:
            raise CommandError(error) from error
        self.stdout.write(self.style.SUCCESS(f"Created user {user.email}."))
