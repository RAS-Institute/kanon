"""`kanon catalogue status`: validation counts and the rejected records with their notes."""

from datetime import UTC, datetime

import pytest
import respx

from kanon.accounts.permissions import Scope
from kanon.catalogue.models import Requirement, Verdict
from kanon.cli.main import main
from kanon_catalogue import wire
from kanon_catalogue.loader import RecordKind
from tests.cli.server import SERVER, TOKEN, counts, forward_to_django
from tests.factories import import_catalogue, make_api_token, make_user, make_validation_decision

VALIDATION = f"{SERVER}/api/v1/catalogue/versions/example/0.1/validation"
STATUS = ["catalogue", "status", "example", "0.1", "--server", SERVER]


def record(key: str, state: wire.ValidationState, note: str = "") -> wire.RecordValidation:
    decided = state is not wire.ValidationState.UNVALIDATED
    return wire.RecordValidation(
        record_type=RecordKind.REQUIREMENT,
        key=key,
        content_hash="c" * 64,
        state=state,
        validator="validator@example.org" if decided else None,
        decided_at=datetime(2026, 12, 1, tzinfo=UTC) if decided else None,
        note=note,
    )


def validation_reply() -> wire.CatalogueValidation:
    layer = wire.LayerValidation(
        member_state="XX",
        version="0.1",
        state=wire.VersionState.DRAFT,
        bundle_hash="b" * 64,
        validation=counts(rejected=1),
        records=[record("xx:law:s5", wire.ValidationState.REJECTED, "Cites the repealed act.")],
    )
    return wire.CatalogueValidation(
        framework="example",
        version="0.1",
        state=wire.VersionState.DRAFT,
        bundle_hash="a" * 64,
        validation=counts(unvalidated=1, accepted=1, rejected=1),
        records=[
            record("example:art1", wire.ValidationState.ACCEPTED),
            record(
                "example:art2",
                wire.ValidationState.REJECTED,
                "Quotes the recital, not the article.",
            ),
            record("example:art3", wire.ValidationState.UNVALIDATED),
        ],
        national_layers=[layer],
    )


def test_status_prints_counts_and_each_rejected_record_with_its_note(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KANON_TOKEN", TOKEN)
    respx_mock.get(VALIDATION).respond(200, content=validation_reply().model_dump_json())

    assert main(STATUS) == 0

    out = capsys.readouterr().out.splitlines()
    assert out == [
        "example 0.1",
        "  state: draft",
        f"  hash: {'a' * 64}",
        "  records: 1 unvalidated, 1 accepted, 1 rejected",
        "  rejected requirement example:art2: Quotes the recital, not the article.",
        "national layer XX 0.1",
        "  state: draft",
        f"  hash: {'b' * 64}",
        "  records: 0 unvalidated, 0 accepted, 1 rejected",
        "  rejected requirement xx:law:s5: Cites the repealed act.",
    ]


def test_status_of_an_unknown_version_exits_3(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("KANON_TOKEN", TOKEN)
    body = '{"error": {"code": "not_found", "message": "Not found."}}'
    respx_mock.get(VALIDATION).respond(404, content=body)

    assert main(STATUS) == 3

    assert "404 not_found" in capsys.readouterr().err


@pytest.mark.django_db
def test_status_reads_a_rejection_from_a_kanon_server(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    version = import_catalogue().catalogue_version
    requirement = Requirement.objects.get(catalogue_version=version, key="example:art2")
    make_validation_decision(requirement, Verdict.REJECTED, note="Wrong paragraph.")
    issued = make_api_token(make_user(is_staff=True), [Scope.CATALOGUE_READ])
    monkeypatch.setenv("KANON_TOKEN", issued.plaintext)
    respx_mock.get(VALIDATION).mock(side_effect=forward_to_django)

    assert main(STATUS) == 0

    assert "  rejected requirement example:art2: Wrong paragraph.\n" in capsys.readouterr().out
