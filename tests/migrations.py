"""Move the test database between migrations.

Going back unapplies the migrations of other apps that depend on the one undone. A test that
commits must therefore bring every app forward again, not only its own: a later test would
otherwise find a table missing. `latest_migrations_after` (`tests/conftest.py`) does so also when
the test stops half way. A test inside a transaction needs neither: its rollback undoes both.
"""

from typing import Any

from django.db import connection
from django.db.migrations.executor import MigrationExecutor


def migrate(target: tuple[str, str]) -> Any:
    """Migrate the app that `target` names to that migration; the historical apps as of it."""
    executor = MigrationExecutor(connection)
    executor.migrate([target])
    return executor.loader.project_state(target).apps


def migrate_to_latest() -> None:
    """Bring every app to its latest migration."""
    executor = MigrationExecutor(connection)
    executor.migrate(executor.loader.graph.leaf_nodes())
