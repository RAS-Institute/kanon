"""The gap report's snapshot: what it records, what it leaves out, and that it is a function of
the run's frozen inputs and its decisions."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from django.db import DatabaseError, connection, transaction
from django.test.utils import CaptureQueriesContext

from kanon import __version__
from kanon.accounts.errors import AppendOnlyError, CapabilityRequiredError
from kanon.accounts.models import User
from kanon.accounts.permissions import Role
from kanon.ai.identity import ModelNameSource
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.catalogue.models import NationalLayerVersion, Verdict
from kanon.catalogue.services.withdraw import withdraw
from kanon.documents.chunking import CHUNKER_VERSION
from kanon.documents.services.delete import delete
from kanon.matching.errors import RunNotReadyError
from kanon.matching.models import AssessmentRun, Rationale, RationaleState, ReviewVerdict, RunState
from kanon.matching.selectors import run_coverage
from kanon.matching.services.assess import assess
from kanon.matching.services.decide import decide
from kanon.matching.spaces import current_space
from kanon.reports.models import GapReport, PdfRendering
from kanon.reports.schema import GapReportSnapshot, json_schema_text
from kanon.reports.selectors import reports_of_organisation
from kanon.reports.services import generate
from kanon_catalogue.hashing import exact_hash
from tests.factories import (
    import_catalogue,
    import_published_catalogue,
    make_member,
    make_ready_document,
    make_run,
    make_user,
    make_validation_decision,
    make_validator,
    publish_counted,
    without_rerank,
)
from tests.kanon_catalogue.fixture_bundle import (
    layer_version_copy,
    replace_in,
    two_example_bundle,
)
from tests.matching.test_assess import INVENTORY, PASSWORDS, VISITORS, member_organisation
from tests.matching.test_review import ART1, art1, examples_of, proposal_of, proposals_of

SCHEMA_FILE = Path(__file__).resolve().parents[2] / "schemas" / "gap-report-1.json"
WRITE_SCHEMA_FILE = (
    'uv run python manage.py shell --no-imports -c "from pathlib import Path; '
    "from kanon.reports.schema import json_schema_text; "
    "Path('schemas/gap-report-1.json').write_text(json_schema_text(), encoding='utf-8')\""
)

pytestmark = pytest.mark.usefixtures("fake_models")


def reviewable_run(tmp_path: Path) -> tuple[AssessmentRun, User]:
    """A ready run, with no decision, of one document against the two-example bundle and both
    its national layers; and the organisation's owner."""
    version = import_published_catalogue(two_example_bundle(tmp_path)).catalogue_version
    organisation, owner = member_organisation()
    document = make_ready_document(organisation, owner, [VISITORS, INVENTORY, PASSWORDS])
    run = make_run(owner, version, [document], ["YY", "XX"])
    assess(run.pk, organisation.pk)
    run.refresh_from_db()
    return run, owner


def requirement_in(report: GapReport, key: str = ART1) -> dict[str, Any]:
    (found,) = [each for each in report.snapshot["requirements"] if each["key"] == key]
    return dict(found)


def without_generation_time(report: GapReport) -> dict[str, Any]:
    provenance = dict(report.snapshot["provenance"])
    del provenance["generated_at"]
    return {**report.snapshot, "provenance": provenance}


# The schema


def test_the_committed_schema_file_is_the_one_the_models_give() -> None:
    assert SCHEMA_FILE.read_text(encoding="utf-8") == json_schema_text(), (
        f"schemas/gap-report-1.json is out of date. Write it again with: {WRITE_SCHEMA_FILE}"
    )


def test_the_stored_snapshot_satisfies_the_schema_and_its_hash(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, [], "", owner)

    report = generate(run, owner)

    report.refresh_from_db()
    parsed = GapReportSnapshot.model_validate(report.snapshot)
    assert parsed.model_dump(mode="json") == report.snapshot
    assert report.schema_version == parsed.schema_version == 1
    assert report.snapshot_sha256 == exact_hash(report.snapshot)


# Provenance


def test_the_provenance_equals_the_runs_frozen_inputs(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)
    make_validation_decision(art1(run), Verdict.ACCEPTED)
    provision = NationalLayerVersion.objects.get(member_state="YY").provisions.earliest("id")
    make_validation_decision(provision, Verdict.REJECTED)

    provenance = generate(run, owner).snapshot["provenance"]

    version = run.catalogue_version
    layers = {layer.member_state: layer for layer in run.national_layers.all()}
    assert provenance.pop("generated_at")
    assert provenance == {
        "kanon_version": __version__,
        "catalogue": {
            "framework": "example",
            "version": "0.1",
            "bundle_hash": version.bundle_hash,
            "withdrawn": False,
            "validation": {"unvalidated": 3, "accepted": 1, "rejected": 0},
        },
        "national_layers": [
            {
                "member_state": "XX",
                "version": "0.1",
                "bundle_hash": layers["XX"].bundle_hash,
                "withdrawn": False,
                "validation": {"unvalidated": 2, "accepted": 0, "rejected": 0},
            },
            {
                "member_state": "YY",
                "version": "0.1",
                "bundle_hash": layers["YY"].bundle_hash,
                "withdrawn": False,
                "validation": {"unvalidated": 1, "accepted": 0, "rejected": 1},
            },
        ],
        "embedding_model": {"name": "fake-embed", "space_fingerprint": run.space.fingerprint},
        "reranking_model": {"name": "fake-rerank", "name_source": "named_in_call"},
        "run_parameters": run.parameters,
        "floor_score": None,
        "chunker_version": CHUNKER_VERSION,
    }


def test_the_floor_is_the_one_the_run_was_ranked_under_whatever_the_space_has_later(
    tmp_path: Path,
) -> None:
    space = current_space()
    assert space is not None
    space.floor_score = 0.25
    space.save()
    run, owner = reviewable_run(tmp_path)
    space.floor_score = 0.75
    space.save()

    run.refresh_from_db()

    assert run.floor_score == 0.25
    assert generate(run, owner).snapshot["provenance"]["floor_score"] == 0.25


def test_a_reranking_model_name_declared_by_the_operator_is_recorded_as_such(
    tmp_path: Path,
) -> None:
    run, owner = reviewable_run(tmp_path)
    AssessmentRun.objects.for_organisation(run.organisation).filter(pk=run.pk).update(
        rerank_model_name="declared-model",
        rerank_model_name_source=ModelNameSource.DECLARED_BY_OPERATOR,
    )

    provenance = generate(run, owner).snapshot["provenance"]

    assert provenance["reranking_model"] == {
        "name": "declared-model",
        "name_source": "declared_by_operator",
    }


def test_a_run_that_reranked_nothing_and_chose_no_member_state_records_neither() -> None:
    without_rerank()
    version = import_published_catalogue().catalogue_version
    organisation, owner = member_organisation()
    run = make_run(owner, version, [make_ready_document(organisation, owner, [INVENTORY])])
    assess(run.pk, organisation.pk)

    report = generate(run, owner)

    assert report.snapshot["provenance"]["reranking_model"] is None
    assert report.snapshot["provenance"]["national_layers"] == []
    assert requirement_in(report)["national"] == []


def test_a_layer_corrected_after_the_run_leaves_the_report_on_the_layer_the_run_used(
    tmp_path: Path,
) -> None:
    version = import_published_catalogue().catalogue_version
    organisation, owner = member_organisation()
    document = make_ready_document(organisation, owner, [INVENTORY])
    run = make_run(owner, version, [document], ["XX"])
    assess(run.pk, organisation.pk)
    root = layer_version_copy(tmp_path, "0.2")
    replace_in(root, "national/xx/provisions/art1.yaml", "Operators keep", "All operators keep")
    import_published_layer(root)

    (layer,) = generate(run, owner).snapshot["provenance"]["national_layers"]

    assert layer["version"] == "0.1"
    assert layer["bundle_hash"] == run.national_layers.get().bundle_hash
    assert layer["withdrawn"] is True


def test_a_withdrawal_after_the_run_is_in_the_next_report_and_not_in_the_one_issued(
    tmp_path: Path,
) -> None:
    run, owner = reviewable_run(tmp_path)
    issued = generate(run, owner)
    before = (issued.snapshot, issued.snapshot_sha256)
    withdraw(run.catalogue_version, make_validator())

    later = generate(run, owner)

    issued.refresh_from_db()
    assert (issued.snapshot, issued.snapshot_sha256) == before
    assert issued.snapshot["provenance"]["catalogue"]["withdrawn"] is False
    assert later.snapshot["provenance"]["catalogue"]["withdrawn"] is True


def import_published_layer(root: Path) -> None:
    """Import the bundle's corrected layer over the published catalogue version, and publish it,
    which withdraws the layer before it."""
    (layer,) = import_catalogue(root).layers
    publish_counted(layer.layer_version)


# Content


def test_the_report_names_the_organisation_the_run_and_its_documents(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)

    snapshot = generate(run, owner).snapshot

    document = run.documents.for_organisation(run.organisation).get()
    assert snapshot["organisation"] == {"name": run.organisation.name}
    assert snapshot["run"] == {"id": str(run.public_id), "name": run.name}
    assert snapshot["documents"] == [
        {
            "title": document.title,
            "original_filename": document.original_filename,
            "sha256": document.sha256,
        }
    ]


def test_an_accepted_passage_is_quoted_with_its_source_reviewer_and_the_examples_it_covers(
    tmp_path: Path,
) -> None:
    run, _ = reviewable_run(tmp_path)
    reviewer = make_member(run.organisation, Role.REVIEWER)
    reviewer.name = "Example Reviewer"
    reviewer.save()
    proposal = proposal_of(run, INVENTORY)
    first, _ = examples_of(run.catalogue_version, ART1)
    make_validation_decision(first, Verdict.ACCEPTED)
    decision = decide(proposal, ReviewVerdict.ACCEPTED, [first], "Section 2.", reviewer)

    (evidence,) = requirement_in(generate(run, reviewer))["accepted_evidence"]

    assert datetime.fromisoformat(evidence.pop("decided_at")) == decision.created_at
    assert evidence == {
        "passage_text": INVENTORY,
        "document_title": proposal.passage.document.title,
        "document_sha256": proposal.passage.document.sha256,
        "locator": {"page_start": None, "page_end": None, "heading_path": []},
        "reviewer": "Example Reviewer",
        "note": "Section 2.",
        "evidence_examples": [
            {
                "key": first.key,
                "text": first.text,
                "source": {
                    "identifier": "EXAMPLE-GUIDANCE-1",
                    "url": "https://example.org/example-guidance",
                    "locator": "Section 1",
                },
                "validation_state": "accepted",
            }
        ],
    }


def test_a_reviewer_without_a_name_is_given_by_email_address(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, [], "", owner)

    (evidence,) = requirement_in(generate(run, owner))["accepted_evidence"]

    assert evidence["reviewer"] == owner.email


def test_a_requirement_is_quoted_with_its_validation_state_and_national_provisions(
    tmp_path: Path,
) -> None:
    run, owner = reviewable_run(tmp_path)
    requirement = art1(run)
    make_validation_decision(requirement, Verdict.ACCEPTED)

    report = generate(run, owner)

    entry = requirement_in(report)
    assert (entry["locator"], entry["title"]) == ({"article": "1"}, requirement.title)
    assert (entry["text"], entry["validation_state"]) == (requirement.text, "accepted")
    assert entry["source"] == {
        "identifier": "EXAMPLE-ACT-1",
        "url": "https://example.org/example-act",
        "locator": "Article 1",
    }
    assert [each["member_state"] for each in entry["national"]] == ["XX", "YY"]
    assert entry["national"][0]["provisions"] == [
        {
            "locator": "Section 5",
            "text": "An operator keeps a list of its network and information systems",
            "source": {
                "identifier": "XX-EXAMPLE-LAW-5",
                "url": "https://example.org/xx-example-law",
                "locator": "Section 5",
            },
            "note": "",
            "relation": "implements",
            "summary": {
                "text": "Operators keep and review a list of their systems.",
                "origin": "human",
            },
            "validation_state": "unvalidated",
        }
    ]
    assert requirement_in(report, "example:art2")["national"][0]["provisions"] == [
        {
            "locator": "",
            "text": "",
            "source": None,
            "note": (
                "Searched the whole text of the Example National Law; "
                "no provision on incident reporting."
            ),
            "relation": "none_found",
            "summary": None,
            "validation_state": "unvalidated",
        }
    ]


@pytest.mark.parametrize("ticked", [0, 1, 2])
def test_uncovered_evidence_examples_are_the_complement_of_the_covered_ones(
    tmp_path: Path, ticked: int
) -> None:
    run, owner = reviewable_run(tmp_path)
    examples = examples_of(run.catalogue_version, ART1)
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, examples[:ticked], "", owner)

    entry = requirement_in(generate(run, owner))

    assert len(examples) == 2
    covered = [
        example["key"]
        for each in entry["accepted_evidence"]
        for example in each["evidence_examples"]
    ]
    uncovered = [example["key"] for example in entry["uncovered_evidence_examples"]]
    assert covered == [example.key for example in examples[:ticked]]
    assert uncovered == [example.key for example in examples[ticked:]]


def test_naming_more_evidence_examples_makes_no_more_queries(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)
    proposal = proposal_of(run, INVENTORY)
    examples = examples_of(run.catalogue_version, ART1)
    counts = []
    for ticked in (1, 2):
        decide(proposal, ReviewVerdict.ACCEPTED, examples[:ticked], "", owner)
        with CaptureQueriesContext(connection) as queries:
            generate(run, owner)
        counts.append(len(queries))

    assert counts[0] == counts[1]


def test_the_statuses_are_those_of_the_runs_coverage(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, [], "", owner)

    snapshot = generate(run, owner).snapshot

    statuses = [(each["key"], each["status"]) for each in snapshot["requirements"]]
    assert statuses == [
        (entry.requirement.key, entry.coverage.status) for entry in run_coverage(run)
    ]
    assert statuses == [(ART1, "partial"), ("example:art2", "evidence_proposed")]


def test_rejected_and_undecided_proposals_are_counted_and_not_listed(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)
    decide(proposal_of(run, VISITORS), ReviewVerdict.REJECTED, [], "Not relevant here.", owner)

    report = generate(run, owner)

    entry = requirement_in(report)
    assert (entry["rejected_proposals"], entry["undecided_proposals"]) == (1, 2)
    assert entry["accepted_evidence"] == []
    stored = json.dumps(report.snapshot)
    assert all(text not in stored for text in (VISITORS, PASSWORDS, "Not relevant here."))


def test_the_report_carries_the_disclaimer(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)

    disclaimer = generate(run, owner).snapshot["disclaimer"]

    assert "that a person confirmed as evidence" in disclaimer
    assert "It is not a statement of compliance" in disclaimer


# A function of the run's inputs and its decisions


def test_two_reports_of_an_unchanged_run_differ_only_in_their_generation_time(
    tmp_path: Path,
) -> None:
    run, owner = reviewable_run(tmp_path)
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, [], "", owner)

    first, second = generate(run, owner), generate(run, owner)

    assert first.snapshot_sha256 != second.snapshot_sha256
    assert exact_hash(without_generation_time(first)) == exact_hash(without_generation_time(second))
    assert list(reports_of_organisation(run.organisation)) == [second, first]


def test_a_later_decision_changes_the_next_report_and_not_the_one_issued(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)
    issued = generate(run, owner)
    before = issued.snapshot
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, [], "", owner)

    later = generate(run, owner)

    issued.refresh_from_db()
    assert issued.snapshot == before
    assert requirement_in(issued)["accepted_evidence"] == []
    assert len(requirement_in(later)["accepted_evidence"]) == 1


def test_rationales_are_absent_from_the_report_and_deleting_them_changes_nothing(
    tmp_path: Path,
) -> None:
    run, owner = reviewable_run(tmp_path)
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, [], "", owner)
    Rationale.objects.bulk_create(
        Rationale(
            organisation=run.organisation,
            proposal=proposal,
            state=RationaleState.READY,
            text="An explanation a machine wrote.",
            model_name="explaining-model",
        )
        for proposal in proposals_of(run)
    )
    ranks = [(each.pk, each.rank, each.similarity) for each in proposals_of(run)]
    coverage = [entry.coverage for entry in run_coverage(run)]

    with_rationales = generate(run, owner)
    deleted, _ = Rationale.objects.for_organisation(run.organisation).delete()
    without_rationales = generate(run, owner)

    assert deleted == 3
    stored = json.dumps(with_rationales.snapshot)
    assert "An explanation a machine wrote." not in stored
    assert "explaining-model" not in stored
    assert without_generation_time(with_rationales) == without_generation_time(without_rationales)
    assert [(each.pk, each.rank, each.similarity) for each in proposals_of(run)] == ranks
    assert [entry.coverage for entry in run_coverage(run)] == coverage


# Issuing


def test_an_issued_report_keeps_its_content_when_a_document_it_quotes_is_deleted(
    tmp_path: Path,
) -> None:
    run, owner = reviewable_run(tmp_path)
    proposal = proposal_of(run, INVENTORY)
    decide(proposal, ReviewVerdict.ACCEPTED, [], "", owner)
    issued = generate(run, owner)
    before = (issued.snapshot, issued.snapshot_sha256)

    delete(proposal.passage.document, owner)
    later = generate(run, owner)

    issued.refresh_from_db()
    assert (issued.snapshot, issued.snapshot_sha256) == before
    assert requirement_in(issued)["accepted_evidence"][0]["passage_text"] == INVENTORY
    assert issued.snapshot["deleted_documents"] == 0
    assert (later.snapshot["documents"], later.snapshot["deleted_documents"]) == ([], 1)
    assert requirement_in(later)["status"] == "no_evidence_found"


def test_a_report_is_never_changed_nor_deleted(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)
    report = generate(run, owner)

    with pytest.raises(AppendOnlyError):
        report.save()
    with pytest.raises(AppendOnlyError):
        report.delete()
    rows = reports_of_organisation(run.organisation).filter(pk=report.pk)
    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        rows.update(snapshot={})
    # Its PDF, which can be written again, would keep it before the trigger is asked.
    PdfRendering.objects.for_organisation(run.organisation).filter(report=report).delete()
    with pytest.raises(DatabaseError, match="immutable"), transaction.atomic():
        rows.delete()


def test_generating_records_an_event_with_the_reports_hash(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)

    report = generate(run, owner)

    event = AuditEvent.objects.get(action=actions.GAP_REPORT_GENERATED)
    assert (event.actor, event.organisation) == (owner, run.organisation)
    assert (event.target_type, event.target_id) == ("reports.gapreport", str(report.pk))
    assert event.data == {"run_id": run.pk, "snapshot_sha256": report.snapshot_sha256}


def test_a_run_that_is_not_ready_has_no_report(tmp_path: Path) -> None:
    run, owner = reviewable_run(tmp_path)
    AssessmentRun.objects.for_organisation(run.organisation).filter(pk=run.pk).update(
        state=RunState.RUNNING
    )

    with pytest.raises(RunNotReadyError):
        generate(run, owner)


def test_the_run_and_its_documents_are_locked_before_the_report_reads_them(
    tmp_path: Path,
) -> None:
    run, owner = reviewable_run(tmp_path)

    with CaptureQueriesContext(connection) as queries:
        generate(run, owner)

    statements = [each["sql"] for each in queries]
    locks = [
        next(i for i, sql in enumerate(statements) if f'FROM "{table}"' in sql and " FOR " in sql)
        for table in ("matching_assessmentrun", "documents_document")
    ]
    first_read = next(i for i, sql in enumerate(statements) if 'FROM "matching_proposal"' in sql)
    assert locks == sorted(locks)
    assert locks[-1] < first_read


def test_a_member_of_one_organisation_neither_generates_nor_finds_anothers_report(
    tmp_path: Path,
) -> None:
    run, owner = reviewable_run(tmp_path)
    report = generate(run, owner)
    other, other_owner = member_organisation()

    for stranger in (other_owner, make_user()):
        with pytest.raises(CapabilityRequiredError):
            generate(run, stranger)

    assert not reports_of_organisation(other).filter(public_id=report.public_id).exists()
    assert list(reports_of_organisation(run.organisation)) == [report]
