"""`kanon catalogue push`: check locally, pack, upload, print the server's answer."""

from pathlib import Path

import httpx
import pytest
import respx

from kanon.accounts.permissions import Scope
from kanon.catalogue.models import CatalogueVersion, VersionState
from kanon.cli.main import main
from kanon_catalogue import wire
from kanon_catalogue.bundle import pack
from tests.cli.server import SERVER, TOKEN, error_reply, forward_to_django, import_reply
from tests.factories import make_api_token, make_user
from tests.kanon_catalogue.fixture_bundle import MINIMAL, minimal_copy, replace_in

BUNDLES = f"{SERVER}/api/v1/catalogue/bundles"
PUSH = ["catalogue", "push", str(MINIMAL), "--server", SERVER]


@pytest.fixture(autouse=True)
def token_in_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KANON_TOKEN", TOKEN)


def test_push_uploads_the_packed_bundle_with_the_token(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    route = respx_mock.post(BUNDLES).respond(201, content=import_reply().model_dump_json())

    assert main(PUSH) == 0

    request = route.calls.last.request
    assert request.content == pack(MINIMAL)
    assert request.headers["Content-Type"] == "application/gzip"
    assert request.headers["Authorization"] == f"Bearer {TOKEN}"
    out = capsys.readouterr().out
    assert out.startswith("example 0.1: created\n")
    assert "records: 3 unvalidated, 0 accepted, 0 rejected" in out
    assert "national layer XX 0.1: created" in out


def test_push_of_a_bundle_with_problems_sends_nothing_and_exits_1(
    tmp_path: Path, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    root = minimal_copy(tmp_path)
    replace_in(root, "requirements/art2.yaml", "language: en", "language: english")
    route = respx_mock.post(BUNDLES)

    assert main(["catalogue", "push", str(root), "--server", SERVER]) == 1

    assert not route.called
    assert capsys.readouterr().out.startswith("requirements/art2.yaml: /text/language: ")


def test_push_prints_the_problems_the_server_found_and_exits_1(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    problem = wire.BundleProblem(
        file="requirements/art1.yaml", pointer="/text/verbatim", message="not in the snapshot"
    )
    body = error_reply("bundle_invalid", "The catalogue bundle has 1 problem(s).", [problem])
    respx_mock.post(BUNDLES).respond(422, content=body)

    assert main(PUSH) == 1

    captured = capsys.readouterr()
    assert captured.out == "requirements/art1.yaml: /text/verbatim: not in the snapshot\n"
    assert "422 bundle_invalid" in captured.err


def test_push_refused_by_the_server_exits_3(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    body = error_reply("scope_required", "This token lacks the scope catalogue:write.")
    respx_mock.post(BUNDLES).respond(403, content=body)

    assert main(PUSH) == 3

    assert "lacks the scope catalogue:write" in capsys.readouterr().err


def test_push_to_an_unreachable_server_exits_3(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    respx_mock.post(BUNDLES).mock(side_effect=httpx.ConnectError("refused"))

    assert main(PUSH) == 3

    assert f"could not reach {SERVER}" in capsys.readouterr().err


def test_push_does_not_follow_a_redirect(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    respx_mock.post(BUNDLES).respond(307, headers={"Location": "http://elsewhere.test/"})

    assert main(PUSH) == 3

    assert "307" in capsys.readouterr().err


def test_push_of_an_unreadable_reply_exits_3(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    respx_mock.post(BUNDLES).respond(200, content=b"<html>proxy page</html>")

    assert main(PUSH) == 3

    assert "cannot read" in capsys.readouterr().err


@pytest.mark.django_db
def test_push_creates_a_draft_version_on_a_kanon_server(
    respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    issued = make_api_token(make_user(is_staff=True), [Scope.CATALOGUE_WRITE])
    monkeypatch.setenv("KANON_TOKEN", issued.plaintext)
    respx_mock.post(BUNDLES).mock(side_effect=forward_to_django)

    assert main(PUSH) == 0

    version = CatalogueVersion.objects.get()
    assert (version.framework, version.version, version.state) == (
        "example",
        "0.1",
        VersionState.DRAFT,
    )
