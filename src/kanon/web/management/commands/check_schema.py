"""`manage.py check_schema`: refuse a database whose schema is not the one this version of Kanon
was written for.

The production web server and worker run it before they start (deploy/docker-compose.yml). A
migration missing from the database means that an upgrade was not finished; one that Kanon does
not know means that an older version was started on a newer database, which `migrate --check` does
not notice.
"""

from typing import Any

from django.core.management.base import BaseCommand
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from kanon.web.errors import SchemaAheadError, SchemaBehindError


class Command(BaseCommand):
    help = "Check that the database has exactly the migrations of this version of Kanon."

    def handle(self, *_args: Any, **_options: Any) -> None:
        executor = MigrationExecutor(connection)
        loader = executor.loader
        if executor.migration_plan(loader.graph.leaf_nodes()):
            raise SchemaBehindError
        unknown = sorted(set(loader.applied_migrations) - set(loader.disk_migrations))
        if unknown:
            raise SchemaAheadError(unknown)
        self.stdout.write("The database schema is the one this version of Kanon knows.")
