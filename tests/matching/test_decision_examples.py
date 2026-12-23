"""The evidence examples a decision names are as fixed as the decision:
once the decision is committed, the database refuses to add, change or remove them, through
the ORM or raw SQL, except when the decision itself goes with its document.

These tests commit, so that a refusal the database defers to the commit is reached; each change
runs in a transaction of its own."""

from collections.abc import Callable

import pytest
from django.db import DatabaseError, connection, transaction

from kanon.catalogue.models import EvidenceExample
from kanon.documents.services.delete import delete
from kanon.matching.coverage import CoverageStatus
from kanon.matching.models import AssessmentRun, Decision, Proposal, ReviewVerdict
from kanon.matching.selectors import run_coverage
from kanon.matching.services.decide import decide
from tests.matching.test_assess import INVENTORY
from tests.matching.test_review import ART1, decisions_on, examples_of, proposal_of, ranked_run
from tests.migrations import migrate, migrate_to_latest

Change = Callable[[Decision, EvidenceExample], object]

pytestmark = pytest.mark.usefixtures("committed_db", "fake_models_without_rerank")


def art1_coverage(run: AssessmentRun) -> tuple[CoverageStatus, dict[int, tuple[int, ...]]]:
    (entry,) = [entry for entry in run_coverage(run) if entry.requirement.key == ART1]
    return entry.coverage.status, entry.coverage.covering


def example_rows(decision: Decision) -> list[tuple[int, int]]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT decision_id, evidenceexample_id FROM matching_decision_evidence_examples "
            "WHERE decision_id = %s ORDER BY evidenceexample_id",
            [decision.pk],
        )
        return list(cursor.fetchall())


def sql(statement: str) -> Change:
    def run(decision: Decision, example: EvidenceExample) -> None:
        with connection.cursor() as cursor:
            cursor.execute(statement, {"decision": decision.pk, "example": example.pk})

    return run


REMOVALS: dict[str, Change] = {
    "clear": lambda decision, _example: decision.evidence_examples.clear(),
    "remove": lambda decision, example: decision.evidence_examples.remove(example),
    "set to none": lambda decision, _example: decision.evidence_examples.set([]),
    "raw delete": sql(
        "DELETE FROM matching_decision_evidence_examples WHERE decision_id = %(decision)s"
    ),
    "raw update": sql(
        "UPDATE matching_decision_evidence_examples SET evidenceexample_id = %(example)s "
        "WHERE decision_id = %(decision)s"
    ),
}

ADDITIONS: dict[str, Change] = {
    "add": lambda decision, example: decision.evidence_examples.add(example),
    "set": lambda decision, example: decision.evidence_examples.set([example]),
    "raw insert": sql(
        "INSERT INTO matching_decision_evidence_examples (decision_id, evidenceexample_id) "
        "VALUES (%(decision)s, %(example)s)"
    ),
}


def accepted(*, ticked: bool) -> tuple[AssessmentRun, Decision, EvidenceExample]:
    """A ranked run, its owner's acceptance of the inventory passage, with ART1's one evidence
    example ticked or none, and that example."""
    run, owner = ranked_run()
    (example,) = examples_of(run.catalogue_version, ART1)
    proposal = proposal_of(run, INVENTORY)
    examples = [example] if ticked else []
    return run, decide(proposal, ReviewVerdict.ACCEPTED, examples, "", owner), example


def refused(change: Change, decision: Decision, example: EvidenceExample) -> None:
    with pytest.raises(DatabaseError, match="append-only"), transaction.atomic():
        change(decision, example)


@pytest.mark.parametrize("change", REMOVALS.values(), ids=REMOVALS.keys())
def test_the_examples_of_a_recorded_decision_are_never_removed_nor_changed(change: Change) -> None:
    run, decision, example = accepted(ticked=True)
    before = art1_coverage(run)

    refused(change, decision, example)

    assert before[0] == CoverageStatus.EVIDENCE_ACCEPTED
    assert art1_coverage(run) == before
    assert example_rows(decision) == [(decision.pk, example.pk)]
    assert decisions_on(decision.proposal) == [decision]


@pytest.mark.parametrize("change", ADDITIONS.values(), ids=ADDITIONS.keys())
def test_no_example_is_added_to_a_recorded_decision(change: Change) -> None:
    run, decision, example = accepted(ticked=False)
    before = art1_coverage(run)

    refused(change, decision, example)

    assert before[0] == CoverageStatus.PARTIAL
    assert art1_coverage(run) == before
    assert example_rows(decision) == []


def test_deleting_a_document_deletes_its_decisions_with_their_examples() -> None:
    run, decision, _ = accepted(ticked=True)

    delete(decision.proposal.passage.document, decision.reviewer)

    assert not Decision.objects.for_organisation(run.organisation).exists()
    assert not Proposal.objects.for_organisation(run.organisation).exists()
    assert example_rows(decision) == []


def example_triggers() -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal "
            "AND tgrelid = 'matching_decision_evidence_examples'::regclass"
        )
        return {name for (name,) in cursor.fetchall()}


@pytest.mark.usefixtures("latest_migrations_after")
def test_the_migration_reverses_and_reapplies() -> None:
    migrate(("matching", "0004_rationales"))
    without = example_triggers()
    migrate_to_latest()

    assert without == set()
    assert example_triggers() == {
        "matching_decision_examples_no_insert",
        "matching_decision_examples_no_update",
        "matching_decision_examples_deleted_with_decision",
    }
