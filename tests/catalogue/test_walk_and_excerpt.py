"""The order a validator walks a version's records in, and a quotation's excerpt of its source."""

import pytest

from kanon.catalogue.models import NationalProvision, Requirement, Source, Verdict
from kanon.catalogue.selectors import (
    EXCERPT_CONTEXT,
    next_unvalidated,
    quotation_excerpt,
    records_of_catalogue,
)
from tests.factories import import_catalogue, make_validation_decision


def keys_in_reading_order() -> list[str]:
    version = import_catalogue().catalogue_version
    validations = records_of_catalogue(version, version.national_layers.all())
    return [validation.record.key for validation in validations]


@pytest.mark.django_db
def test_records_are_read_requirement_by_requirement_then_layer_by_layer() -> None:
    assert keys_in_reading_order() == [
        "example:art1",
        "example:art1:ev-001",
        "example:art2",
        "xx:example-law:s5",
        "xx:art2:none-found",
    ]


@pytest.mark.django_db
def test_the_next_unvalidated_record_skips_decided_ones_and_wraps_round() -> None:
    version = import_catalogue().catalogue_version
    art1 = Requirement.objects.get(key="example:art1")
    art2 = Requirement.objects.get(key="example:art2")
    make_validation_decision(art2, Verdict.ACCEPTED)
    validations = records_of_catalogue(version, version.national_layers.all())
    last = NationalProvision.objects.get(key="xx:art2:none-found")

    after_first = next_unvalidated(validations, art1)
    after_last = next_unvalidated(validations, last)
    from_start = next_unvalidated(validations, None)

    assert after_first is not None and after_first.key == "example:art1:ev-001"
    assert after_last is not None and after_last.key == "example:art1"
    assert from_start is not None and from_start.key == "example:art1"


@pytest.mark.django_db
def test_no_next_record_when_every_other_one_is_decided() -> None:
    version = import_catalogue().catalogue_version
    validations = records_of_catalogue(version, [])
    for validation in validations[1:]:
        make_validation_decision(validation.record, Verdict.ACCEPTED)

    assert next_unvalidated(records_of_catalogue(version, []), validations[0].record) is None


def test_the_excerpt_holds_the_context_on_each_side_and_says_where_it_is_cut() -> None:
    before, after = "a" * (EXCERPT_CONTEXT + 50), "z" * (EXCERPT_CONTEXT + 50)
    source = Source(snapshot_text=f"{before} the\n  quo\u00adted text {after}")
    record = Requirement(text="the quoted text", source=source)

    excerpt = quotation_excerpt(record)

    assert excerpt is not None
    assert excerpt.quotation == "the quoted text"
    assert (len(excerpt.before), len(excerpt.after)) == (EXCERPT_CONTEXT, EXCERPT_CONTEXT)
    assert (excerpt.cut_before, excerpt.cut_after) == (True, True)


def test_a_quotation_near_the_start_of_its_source_is_not_cut() -> None:
    record = Requirement(text="Short", source=Source(snapshot_text="Short source."))

    excerpt = quotation_excerpt(record)

    assert excerpt is not None
    assert (excerpt.before, excerpt.quotation, excerpt.after) == ("", "Short", " source.")
    assert (excerpt.cut_before, excerpt.cut_after) == (False, False)


@pytest.mark.parametrize(
    "record",
    [
        NationalProvision(text="", source=None),
        Requirement(text="Quoted", source=Source(snapshot_text="")),
        Requirement(text="Not there", source=Source(snapshot_text="Something else.")),
    ],
    ids=["no-quotation", "no-snapshot", "not-in-snapshot"],
)
def test_no_excerpt_without_a_quotation_found_in_a_stored_snapshot(
    record: Requirement | NationalProvision,
) -> None:
    assert quotation_excerpt(record) is None


@pytest.mark.django_db
def test_the_import_stores_each_sources_snapshot_text() -> None:
    import_catalogue()

    act = Source.objects.get(key="example-act")

    assert act.snapshot_text.startswith("EXAMPLE ACT ON NETWORK RESILIENCE\n")
