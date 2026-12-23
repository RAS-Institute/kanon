"""`manage.py check_schema`: what keeps the production services off a schema they do not know."""

from io import StringIO

import pytest
from django.core.management import CommandError, call_command
from django.db.migrations.recorder import MigrationRecorder

pytestmark = pytest.mark.django_db


def test_a_database_with_every_migration_is_accepted() -> None:
    out = StringIO()

    call_command("check_schema", stdout=out)

    assert "is the one this version of Kanon knows" in out.getvalue()


def test_a_database_that_lacks_a_migration_is_refused() -> None:
    applied = MigrationRecorder.Migration.objects.filter(app="reports", name="0002_pdf_rendering")
    applied.delete()

    with pytest.raises(CommandError, match="lacks migrations"):
        call_command("check_schema")


def test_a_database_with_a_migration_of_a_newer_version_is_refused_by_name() -> None:
    MigrationRecorder.Migration.objects.create(app="reports", name="9999_newer")

    with pytest.raises(CommandError, match=r"newer than this version.*reports\.9999_newer"):
        call_command("check_schema")
