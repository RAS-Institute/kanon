"""`manage.py endaccess`: revoke every API token and end every session.

`deploy/restore.sh` runs it on the restored database before Kanon can start on it: a backup holds
the tokens and sessions of its day, those withdrawn since included. The
change is made by `kanon.accounts.services.end_all_access`, with no actor and origin `cli`: the
operator at the server (`kanon.audit.origins`).
"""

from typing import Any

from django.core.management.base import BaseCommand

from kanon.accounts import services
from kanon.audit.origins import Origin, declared_origin


class Command(BaseCommand):
    help = "Revoke every API token, for good, and end every session. Passwords keep working."

    def handle(self, *_args: Any, **_options: Any) -> None:
        with declared_origin(Origin.CLI):
            tokens, sessions = services.end_all_access(None)
        self.stdout.write(
            self.style.SUCCESS(f"API tokens revoked: {tokens}. Sessions ended: {sessions}.")
        )
