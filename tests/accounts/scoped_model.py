"""An organisation-owned model that exists only in tests, so that scoping can be tested before
any app defines a real one."""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import ClassVar

from django.db import connection, models
from django.db.migrations.state import ProjectState

from kanon.accounts.scoping import (
    OrganisationScoped,
    OrganisationScopedManager,
    same_organisation_foreign_key,
)


class ScopedNote(OrganisationScoped):
    text = models.CharField(max_length=100)

    # Declared for mypy only: the Django plugin types managers for models of installed apps,
    # and this one is deliberately not in one. At run time both come from OrganisationScoped.
    objects: ClassVar[OrganisationScopedManager["ScopedNote"]]
    all_organisations: ClassVar[models.Manager["ScopedNote"]]
    replies: ClassVar[OrganisationScopedManager["ScopedReply"]]

    class Meta:
        # Not an installed app: the model is invisible to migrations and to apps.get_models().
        app_label = "scoping_tests"


class ScopedReply(OrganisationScoped):
    """A second scoped model with a foreign key to the first, for reverse managers and
    `prefetch_related`."""

    note = models.ForeignKey(ScopedNote, on_delete=models.CASCADE, related_name="replies")
    text = models.CharField(max_length=100)

    objects: ClassVar[OrganisationScopedManager["ScopedReply"]]
    all_organisations: ClassVar[models.Manager["ScopedReply"]]

    class Meta:
        app_label = "scoping_tests"


# The line a migration would carry for this relation.
REPLY_NOTE_SAME_ORGANISATION = same_organisation_foreign_key(
    "scoping_tests_scopedreply", "note_id", "scoping_tests_scopednote"
)


@contextmanager
def scoped_note_table() -> Iterator[None]:
    """Create the models' tables, with the same-organisation constraint, for one test; the
    test's transaction rolls them back."""
    with connection.schema_editor() as editor:
        editor.create_model(ScopedNote)
        editor.create_model(ScopedReply)
        REPLY_NOTE_SAME_ORGANISATION.database_forwards(
            "scoping_tests", editor, ProjectState(), ProjectState()
        )
    yield


def reverse_reply_note_constraint() -> None:
    """Run the constraint's migration backwards, as `migrate` to an earlier migration would."""
    with connection.schema_editor() as editor:
        REPLY_NOTE_SAME_ORGANISATION.database_backwards(
            "scoping_tests", editor, ProjectState(), ProjectState()
        )
