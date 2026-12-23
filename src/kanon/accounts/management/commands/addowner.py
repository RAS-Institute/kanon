"""`manage.py addowner`: staff make an active user an owner of an organisation.

The way back in when every owner of an organisation has been deactivated: no member can then
manage members, and the Django admin does not edit memberships. The change and its audit event
are made by `kanon.accounts.services.assign_owner`, with no actor and origin `cli`: the operator
at the server (`kanon.audit.origins`).
"""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from kanon.accounts import services
from kanon.accounts.errors import AccountsError
from kanon.audit.origins import Origin, declared_origin


class Command(BaseCommand):
    help = "Make an existing, active user an owner of an organisation, given by its slug."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("organisation_slug")
        parser.add_argument("email")

    def handle(self, *_args: Any, **options: Any) -> None:
        try:
            with declared_origin(Origin.CLI):
                membership = services.assign_owner(
                    None, organisation_slug=options["organisation_slug"], email=options["email"]
                )
        except AccountsError as error:
            raise CommandError(error) from error
        self.stdout.write(
            self.style.SUCCESS(f"{membership.user} is an owner of {membership.organisation}.")
        )
