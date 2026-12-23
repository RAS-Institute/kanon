"""`manage.py reingest --organisation <slug>`: read every document of an organisation again.

For the operator after a chunker or parser upgrade: passages are derived
data, so each document gets a new generation of passages cut from its stored file by the current
versions, and keeps its earlier generations. A document whose current generation the current
versions cut keeps it, ids included. The jobs are queued here and run in the worker.
"""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from kanon.accounts.errors import AccountsError
from kanon.audit.origins import Origin, declared_origin
from kanon.documents.services.ingest import reingest_organisation


class Command(BaseCommand):
    help = "Queue every document of an organisation, given by its slug, to be read again."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("--organisation", required=True, metavar="SLUG")

    def handle(self, *_args: Any, **options: Any) -> None:
        try:
            with declared_origin(Origin.CLI):
                queued = reingest_organisation(options["organisation"])
        except AccountsError as error:
            raise CommandError(error) from error
        self.stdout.write(self.style.SUCCESS(f"Queued {queued} documents to be read again."))
