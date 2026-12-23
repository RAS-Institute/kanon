"""What the migrations of assessment runs do to the runs already stored."""

import pytest

from tests.factories import make_ready_document, make_run
from tests.matching.test_assess import (
    INVENTORY,
    VISITORS,
    member_organisation,
    published_version,
)
from tests.migrations import migrate, migrate_to_latest

pytestmark = pytest.mark.usefixtures("latest_migrations_after", "fake_models")


def test_a_run_stored_before_is_given_the_number_of_documents_it_still_holds() -> None:
    organisation, owner = member_organisation()
    documents = [make_ready_document(organisation, owner, [text]) for text in (INVENTORY, VISITORS)]
    run = make_run(owner, published_version(), documents)

    migrate(("matching", "0006_run_floor_score"))
    migrate_to_latest()

    run.refresh_from_db()
    assert run.document_count == 2
