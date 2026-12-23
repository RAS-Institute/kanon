"""The wire models the API answers with and the CLI reads: closed sets of values are closed."""

import pytest
from pydantic import ValidationError

from kanon_catalogue import wire


def record(**fields: object) -> dict[str, object]:
    return {
        "record_type": "requirement",
        "key": "example:art1",
        "content_hash": "0" * 64,
        "state": "rejected",
        "validator": None,
        "decided_at": None,
        "note": "",
    } | fields


def test_a_record_validation_reads_its_state_and_type_as_members() -> None:
    parsed = wire.RecordValidation.model_validate(record())

    assert parsed.state is wire.ValidationState.REJECTED
    assert parsed.record_type == "requirement"


@pytest.mark.parametrize(
    "fields", [{"state": "anything"}, {"record_type": "anything"}], ids=["state", "record_type"]
)
def test_a_value_outside_a_closed_set_is_refused(fields: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        wire.RecordValidation.model_validate(record(**fields))


def test_a_version_state_or_an_outcome_outside_its_set_is_refused() -> None:
    counts = {"unvalidated": 0, "accepted": 0, "rejected": 0}
    version = {"version": "0.1", "bundle_hash": "a" * 64, "validation": counts}

    with pytest.raises(ValidationError):
        wire.VersionFields.model_validate(version | {"state": "approved"})
    with pytest.raises(ValidationError):
        wire.LayerImport.model_validate(
            version | {"state": "draft", "member_state": "XX", "outcome": "merged"}
        )
