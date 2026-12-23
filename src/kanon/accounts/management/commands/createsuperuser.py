"""`manage.py createsuperuser`: Django's command of this name, in place of which it runs, with
the user created by `kanon.accounts.services.create_user`.

Django's saves the user itself, so the audit log did not show how an administrator came to be. The
service is called with no actor and origin `cli`, the operator at the server
(`kanon.audit.origins`), and refuses a weak password, which Django's let through. The options and
the environment variables are Django's.
"""

import os
import sys
from argparse import ArgumentParser
from typing import Any

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from kanon.accounts import services
from kanon.accounts.errors import AccountsError
from kanon.accounts.management.commands.createuser import read_password
from kanon.accounts.models import User
from kanon.audit.origins import Origin, declared_origin


class Command(BaseCommand):
    help = "Create an administrator, who logs in with an email address and a password."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--email")
        parser.add_argument(
            "--noinput",
            "--no-input",
            action="store_false",
            dest="interactive",
            help=(
                "Ask nothing: the email address comes from --email or DJANGO_SUPERUSER_EMAIL, the "
                "password from DJANGO_SUPERUSER_PASSWORD. Without a password the user cannot log "
                "in until `changepassword` sets one."
            ),
        )

    def handle(self, *_args: Any, **options: Any) -> None:
        interactive: bool = options["interactive"]
        if interactive and not sys.stdin.isatty():
            no_terminal = "There is no terminal to ask on. Use --noinput."
            raise CommandError(no_terminal)
        email = options["email"] or (
            input("Email address: ") if interactive else os.environ.get("DJANGO_SUPERUSER_EMAIL")
        )
        try:
            email = User._meta.get_field("email").clean(email, None)
            services.require_email_free(email)
            password = (
                read_password() if interactive else os.environ.get("DJANGO_SUPERUSER_PASSWORD")
            )
            with declared_origin(Origin.CLI):
                user = services.create_user(
                    None,
                    email=email,
                    name="",
                    password=password,
                    flags=services.UserFlags(is_staff=True, is_superuser=True),
                )
        except ValidationError as error:
            raise CommandError("; ".join(error.messages)) from error
        except AccountsError as error:
            raise CommandError(error) from error
        self.stdout.write(self.style.SUCCESS(f"Created administrator {user.email}."))
