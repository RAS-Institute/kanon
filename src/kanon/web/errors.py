"""Errors that keep Kanon from starting on a database it was not written for."""

from collections.abc import Iterable

from django.core.management.base import CommandError


class SchemaBehindError(CommandError):
    """The database lacks a migration of this version: an installation or upgrade is unfinished."""

    def __init__(self) -> None:
        super().__init__(
            "The database lacks migrations of this version of Kanon. Take a backup, then run "
            "`manage.py migrate` (deploy/RUNBOOK.md, Upgrading)."
        )


class SchemaAheadError(CommandError):
    """The database has migrations this version does not know: it is an older one."""

    def __init__(self, unknown: Iterable[tuple[str, str]]) -> None:
        names = ", ".join(f"{app}.{name}" for app, name in unknown)
        super().__init__(
            f"The database is newer than this version of Kanon, which does not know {names}. "
            "Start the newer version, or restore the backup taken before the upgrade "
            "(deploy/RUNBOOK.md, Rolling back)."
        )
