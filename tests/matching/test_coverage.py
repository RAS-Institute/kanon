"""Coverage: the status of each requirement of a run, computed on read from its proposals and
the latest decision on each, and the run's overview that shows it."""

import ast
import re
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from django.apps import apps
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from kanon.accounts.permissions import Role
from kanon.catalogue.models import CatalogueVersion
from kanon.catalogue.services.withdraw import withdraw
from kanon.matching.coverage import (
    Coverage,
    CoverageStatus,
    ReviewedProposal,
    ReviewState,
    coverage,
)
from kanon.matching.models import (
    COVERAGE_STATUS_WORDING,
    AssessmentRun,
    Proposal,
    ReviewVerdict,
)
from kanon.matching.selectors import RequirementCoverage, run_coverage, run_overview
from kanon.matching.services.assess import assess
from kanon.matching.services.decide import decide, reject_remaining
from tests.factories import (
    import_published_catalogue,
    logged_in_member,
    make_member,
    make_ready_document,
    make_run,
    make_validator,
)
from tests.kanon_catalogue.fixture_bundle import add_layer_yy, minimal_copy, replace_in
from tests.matching.test_assess import INVENTORY, PASSWORDS, VISITORS, member_organisation
from tests.matching.test_review import (
    ART1,
    art1,
    examples_of,
    proposal_of,
    proposals_of,
    ranked_run,
)

ART2 = "example:art2"
REPOSITORY = Path(__file__).resolve().parents[2]

U, A, R = ReviewState.UNDECIDED, ReviewState.ACCEPTED, ReviewState.REJECTED
NONE = CoverageStatus.NO_EVIDENCE_FOUND
PROPOSED = CoverageStatus.EVIDENCE_PROPOSED
PARTIAL = CoverageStatus.PARTIAL
ACCEPTED = CoverageStatus.EVIDENCE_ACCEPTED


def p(proposal_id: int, state: ReviewState, *examples: int) -> ReviewedProposal:
    """A proposal in a state, naming the evidence examples given."""
    return ReviewedProposal(proposal_id, state, frozenset(examples))


# The truth table of the four statuses (docs/ARCHITECTURE.md section 4): the requirement's evidence
# examples, its proposals, and the status they give.
TRUTH_TABLE = {
    "nothing proposed": ([1], [], NONE),
    "no examples, nothing proposed": ([], [], NONE),
    "all rejected": ([1], [p(1, R), p(2, R)], NONE),
    "one undecided": ([1], [p(1, U)], PROPOSED),
    "no examples, one undecided": ([], [p(1, U)], PROPOSED),
    "rejected, one undecided": ([1], [p(1, R), p(2, U)], PROPOSED),
    "accepted for the requirement in general": ([1], [p(1, A)], PARTIAL),
    "one example of two covered": ([1, 2], [p(1, A, 1)], PARTIAL),
    "an undecided one names the example": ([1], [p(1, A), p(2, U, 1)], PARTIAL),
    "a rejected one names the example": ([1], [p(1, A), p(2, R, 1)], PARTIAL),
    "the one example covered": ([1], [p(1, A, 1)], ACCEPTED),
    "each example by its own": ([1, 2], [p(1, A, 1), p(2, A, 2)], ACCEPTED),
    "no examples, one accepted": ([], [p(1, A)], ACCEPTED),
    "no examples, one of two accepted": ([], [p(1, R), p(2, A)], ACCEPTED),
    "covered, one still undecided": ([1], [p(1, A, 1), p(2, U)], ACCEPTED),
    "an example of another requirement ignored": ([1], [p(1, A, 1, 9)], ACCEPTED),
}


@pytest.mark.parametrize(
    ("examples", "proposals", "status"), TRUTH_TABLE.values(), ids=TRUTH_TABLE.keys()
)
def test_the_status_follows_the_four_definitions(
    examples: list[int], proposals: list[ReviewedProposal], status: CoverageStatus
) -> None:
    assert coverage(examples, proposals).status == status


def test_coverage_lists_the_accepted_proposals_and_what_covers_each_example() -> None:
    result = coverage([10, 20, 30], [p(1, A, 10), p(2, R, 20), p(3, A, 10, 30), p(4, U, 20)])

    assert result == Coverage(PARTIAL, (1, 3), {10: (1, 3), 20: (), 30: (3,)})


# Computed from proposals and decisions


def coverage_of(run: AssessmentRun, key: str) -> RequirementCoverage:
    (entry,) = [entry for entry in run_coverage(run) if entry.requirement.key == key]
    return entry


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_a_run_just_ranked_has_every_requirement_with_evidence_proposed() -> None:
    run, _ = ranked_run()

    entries = run_coverage(run)

    assert [entry.requirement.key for entry in entries] == [ART1, ART2]
    assert [entry.coverage.status for entry in entries] == [PROPOSED] * 2
    assert [(entry.decided, entry.proposed, entry.accepted) for entry in entries] == [
        (0, 3, [])
    ] * 2


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_an_acceptance_naming_the_example_gives_evidence_accepted_and_one_naming_none_partial() -> (
    None
):
    run, owner = ranked_run()
    general = proposal_of(run, VISITORS)
    named = proposal_of(run, INVENTORY)

    decide(general, ReviewVerdict.ACCEPTED, [], "", owner)
    partial = coverage_of(run, ART1)
    decide(named, ReviewVerdict.ACCEPTED, examples_of(run.catalogue_version, ART1), "", owner)
    accepted = coverage_of(run, ART1)

    assert partial.coverage.status == PARTIAL
    assert accepted.coverage.status == ACCEPTED
    assert {each.pk for each in accepted.accepted} == {general.pk, named.pk}
    assert accepted.accepted_example_ids == {
        example.pk for example in examples_of(run.catalogue_version, ART1)
    }


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_accepted_then_reset_is_evidence_proposed_again() -> None:
    run, owner = ranked_run()
    named = proposal_of(run, INVENTORY)
    decide(named, ReviewVerdict.ACCEPTED, examples_of(run.catalogue_version, ART1), "", owner)

    decide(named, ReviewVerdict.RESET, [], "", owner)

    entry = coverage_of(run, ART1)
    assert entry.coverage.status == PROPOSED
    assert entry.accepted == []
    assert entry.accepted_example_ids == set()


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_counts_take_a_reset_proposal_as_undecided_again() -> None:
    run, owner = ranked_run()
    decide(proposal_of(run, INVENTORY), ReviewVerdict.ACCEPTED, [], "", owner)
    decide(proposal_of(run, VISITORS), ReviewVerdict.REJECTED, [], "", owner)
    decide(proposal_of(run, PASSWORDS), ReviewVerdict.REJECTED, [], "", owner)
    decide(proposal_of(run, PASSWORDS), ReviewVerdict.RESET, [], "", owner)

    entry = coverage_of(run, ART1)

    assert (len(entry.accepted), entry.rejected, entry.undecided) == (1, 1, 1)


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_all_rejected_is_no_evidence_found_and_leaves_the_other_requirement_alone() -> None:
    run, owner = ranked_run()
    shown = {each.pk for each in proposals_of(run)}

    reject_remaining(run, art1(run), shown, "", owner)

    assert coverage_of(run, ART1).coverage.status == NONE
    assert coverage_of(run, ART2).coverage.status == PROPOSED


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_a_requirement_without_evidence_examples_needs_one_acceptance() -> None:
    run, owner = ranked_run()
    first, *_ = proposals_of(run, ART2)

    decide(first, ReviewVerdict.ACCEPTED, [], "", owner)

    assert coverage_of(run, ART2).coverage.status == ACCEPTED


def test_coverage_is_never_stored() -> None:
    names = {
        field.name.lower()
        for model in apps.get_app_config("matching").get_models()
        for field in model._meta.get_fields()
    }

    assert not {name for name in names if "coverage" in name or "status" in name}


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_another_organisations_decisions_never_change_a_runs_coverage() -> None:
    own, _ = ranked_run()
    theirs, their_owner = ranked_run()

    decide(proposal_of(theirs, INVENTORY), ReviewVerdict.ACCEPTED, [], "", their_owner)

    assert coverage_of(own, ART1).coverage.status == PROPOSED
    assert coverage_of(theirs, ART1).coverage.status == PARTIAL
    own_passages = {each.passage.organisation_id for each in proposals_of(own)}
    assert own_passages == {own.organisation_id}


# The overview


def run_page(client: Client, run: AssessmentRun) -> str:
    return client.get(reverse("matching:run", args=[run.public_id])).content.decode()


def status_cell(page: str, key: str) -> str:
    """The status a row of the overview shows for the requirement."""
    row = page[page.index(f"<code>{key}</code>") :]
    found = re.search(r'data-status="(\w+)"', row)
    assert found is not None
    return found.group(1)


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_overview_shows_each_status_and_quotes_the_accepted_passage_with_its_source(
    client: Client,
) -> None:
    run, owner = ranked_run()
    logged_in_member(client, run.organisation, Role.VIEWER)
    named = proposal_of(run, INVENTORY)
    decide(named, ReviewVerdict.ACCEPTED, examples_of(run.catalogue_version, ART1), "", owner)
    rejected = {each.pk for each in proposals_of(run, ART2)}
    reject_remaining(run, coverage_of(run, ART2).requirement, rejected, "", owner)

    page = run_page(client, run)

    assert status_cell(page, ART1) == "evidence_accepted"
    assert status_cell(page, ART2) == "no_evidence_found"
    assert "Evidence accepted" in page
    for wording in COVERAGE_STATUS_WORDING.values():
        assert f"<dt>{wording.label}</dt>" in page
        assert str(wording.definition) in page
    assert INVENTORY in page
    assert reverse("documents:detail", args=[named.passage.document.public_id]) in page
    assert PASSWORDS not in page.split("<tbody>")[1].split(f"<code>{ART2}</code>")[0]
    assert "<td>3 / 3</td>" in page


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_overview_has_a_column_per_member_state_with_relation_and_validation_state(
    client: Client, tmp_path: Path
) -> None:
    root = minimal_copy(tmp_path)
    add_layer_yy(root)
    version = import_published_catalogue(root).catalogue_version
    run = ranked_run_of(version, ["XX", "YY"])
    logged_in_member(client, run.organisation, Role.VIEWER)

    page = run_page(client, run)
    overview = run_overview(run)

    assert [layer.member_state for layer in overview.layers] == ["XX", "YY"]
    assert "National provisions, XX" in page
    assert "National provisions, YY" in page
    art1_row, art2_row = overview.rows
    assert [[each.record.key for each in cell] for cell in art1_row.national] == [
        ["xx:example-law:s5"],
        ["yy:example-law:s5"],
    ]
    assert [[each.record.key for each in cell] for cell in art2_row.national] == [
        ["xx:art2:none-found"],
        ["yy:art2:none-found"],
    ]
    assert page.count("Relation: Implements") == 2
    assert page.count("Relation: None found") == 2
    assert "Validation state: Unvalidated" in page


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_run_page_names_each_version_withdrawn_since_and_no_other(
    client: Client, tmp_path: Path
) -> None:
    root = minimal_copy(tmp_path)
    add_layer_yy(root)
    version = import_published_catalogue(root).catalogue_version
    run = ranked_run_of(version, ["XX", "YY"])
    logged_in_member(client, run.organisation, Role.VIEWER)

    assert "Withdrawn" not in run_page(client, run)
    withdraw(run.national_layers.get(member_state="YY"), make_validator())
    layer_withdrawn = run_page(client, run)
    withdraw(version, make_validator())
    both_withdrawn = run_page(client, run)

    assert "Withdrawn: national layer YY 0.1 on example 0.1." in layer_withdrawn
    assert layer_withdrawn.count("Withdrawn") == 1
    assert "Withdrawn: catalogue version example 0.1." in both_withdrawn
    assert both_withdrawn.count("Withdrawn") == 2


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_requirement_page_writes_a_provisions_relation_in_words(client: Client) -> None:
    run = ranked_run_of(import_published_catalogue().catalogue_version, ["XX"])
    logged_in_member(client, run.organisation, Role.VIEWER)

    pages = [
        client.get(reverse("matching:requirement", args=[run.public_id, key])).content.decode()
        for key in ("example:art1", "example:art2")
    ]

    assert "Relation: Implements ·" in pages[0]
    assert "Relation: None found ·" in pages[1]


# Queries


def ranked_run_of(version: CatalogueVersion, member_states: Sequence[str] = ()) -> AssessmentRun:
    organisation, owner = member_organisation()
    document = make_ready_document(organisation, owner, [VISITORS, INVENTORY, PASSWORDS])
    run = make_run(owner, version, [document], member_states)
    assess(run.pk, organisation.pk)
    run.refresh_from_db()
    return run


def bundle_with_requirements(tmp_path: Path, extra: int) -> Path:
    """The minimal bundle, as version 0.2, with `extra` more requirements: copies of the
    second under new keys."""
    root = minimal_copy(tmp_path)
    replace_in(root, "catalogue.yaml", 'version: "0.1"', 'version: "0.2"')
    original = (root / "requirements/art2.yaml").read_text(encoding="utf-8")
    for number in range(3, 3 + extra):
        copy = original.replace("example:art2", f"example:art{number}").replace(
            'article: "2"', f'article: "{number}"'
        )
        (root / f"requirements/art{number}.yaml").write_text(copy, encoding="utf-8")
    return root


def overview_queries(client: Client, run: AssessmentRun) -> tuple[int, int]:
    """The queries of `run_overview`, and of the whole page, for the run."""
    with CaptureQueriesContext(connection) as selector:
        run_overview(run)
    with CaptureQueriesContext(connection) as page:
        assert client.get(reverse("matching:run", args=[run.public_id])).status_code == 200
    return len(selector), len(page)


def accept_each(run: AssessmentRun, proposals: Sequence[Proposal]) -> None:
    """Accept each proposal as its run's organisation's owner, naming no evidence example."""
    owner = make_member(run.organisation, Role.OWNER)
    for each in proposals:
        decide(each, ReviewVerdict.ACCEPTED, [], "", owner)


@pytest.mark.usefixtures("fake_models_without_rerank")
def test_the_overview_makes_the_same_number_of_queries_for_more_requirements_and_decisions(
    client: Client, tmp_path: Path
) -> None:
    small = ranked_run_of(import_published_catalogue().catalogue_version, ["XX"])
    accept_each(small, proposals_of(small)[:1])
    large_root = bundle_with_requirements(tmp_path, extra=4)
    large = ranked_run_of(import_published_catalogue(large_root).catalogue_version, ["XX"])
    accept_each(large, proposals_of(large) + proposals_of(large, "example:art5"))
    logged_in_member(client, small.organisation, Role.VIEWER)
    small_queries = overview_queries(client, small)
    logged_in_member(client, large.organisation, Role.VIEWER)

    large_queries = overview_queries(client, large)

    assert (len(run_coverage(small)), len(run_coverage(large))) == (2, 6)
    assert small_queries == large_queries
    assert large_queries[0] <= 9


# Constraint 1: the four statuses, and no word of a verdict on the organisation


def documented_statuses() -> set[str]:
    """The statuses of docs/ARCHITECTURE.md section 4's table."""
    text = (REPOSITORY / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    table = text[text.index("**Coverage statuses**") : text.index("Coverage is a pure function")]
    return set(re.findall(r"^\| `(\w+)` \|", table, flags=re.MULTILINE))


def test_the_status_strings_are_exactly_the_four_allowed() -> None:
    assert documented_statuses() == {
        "no_evidence_found",
        "evidence_proposed",
        "partial",
        "evidence_accepted",
    }
    assert {status.value for status in CoverageStatus} == documented_statuses()
    assert set(COVERAGE_STATUS_WORDING) == set(CoverageStatus)


FORBIDDEN = re.compile(r"\b(non-compliant|compliant|pass|fail)\b", re.IGNORECASE)
GETTEXT = {
    "_",
    "gettext",
    "gettext_lazy",
    "ngettext",
    "ngettext_lazy",
    "pgettext",
    "pgettext_lazy",
}


def templates() -> list[Path]:
    """Every template, whatever its extension: Django loads any file under `templates`."""
    found = (REPOSITORY / "src").glob("**/templates/**/*")
    return sorted(path for path in found if path.is_file())


def user_facing_strings(path: Path) -> Iterator[str]:
    """The string literals a module hands to gettext."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name in GETTEXT:
            for argument in node.args:
                if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    yield argument.value


def test_no_template_and_no_user_facing_string_uses_a_word_of_verdict() -> None:
    sources = sorted((REPOSITORY / "src/kanon").glob("**/*.py"))
    strings = [text for path in sources for text in user_facing_strings(path)]
    found = [
        f"{path.relative_to(REPOSITORY)}: {match.group(0)}"
        for path in templates()
        for match in FORBIDDEN.finditer(path.read_text(encoding="utf-8"))
    ] + [f"string {text!r}" for text in strings if FORBIDDEN.search(text)]

    assert {path.suffix for path in templates()} >= {".html", ".txt"}
    assert len(strings) > 100
    assert found == []


@pytest.mark.parametrize(
    "text", ["The organisation is compliant.", "Non-compliant", "PASS", "fail"]
)
def test_the_word_check_finds_each_forbidden_word(text: str) -> None:
    assert FORBIDDEN.search(text)
