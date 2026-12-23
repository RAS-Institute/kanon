"""Where the CLI reads its API token from, and where the token must never appear."""

from pathlib import Path

import httpx
import pytest
import respx

from kanon.cli.main import main
from tests.cli.server import SERVER, TOKEN, error_reply
from tests.kanon_catalogue.fixture_bundle import MINIMAL

STATUS = ["catalogue", "status", "example", "0.1", "--server", SERVER]
VALIDATION = f"{SERVER}/api/v1/catalogue/versions/example/0.1/validation"


def authorisation_sent(respx_mock: respx.MockRouter, *arguments: str) -> str:
    route = respx_mock.get(VALIDATION).respond(404, content=error_reply("not_found", "Not found."))
    main([*STATUS, *arguments])
    return str(route.calls.last.request.headers["Authorization"])


def test_the_token_is_read_from_kanon_token(
    respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KANON_TOKEN", TOKEN)

    assert authorisation_sent(respx_mock) == f"Bearer {TOKEN}"


def test_a_token_file_wins_over_kanon_token(
    respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("KANON_TOKEN", "kanon_from-the-environment")
    token_file = tmp_path / "token"
    token_file.write_text(f"{TOKEN}\n", encoding="utf-8")

    assert authorisation_sent(respx_mock, "--token-file", str(token_file)) == f"Bearer {TOKEN}"


def test_without_a_token_the_command_exits_2_and_sends_nothing(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("KANON_TOKEN", raising=False)
    route = respx_mock.get(VALIDATION)

    assert main(STATUS) == 2

    assert not route.called
    assert "set KANON_TOKEN or pass --token-file" in capsys.readouterr().err


def test_an_empty_token_file_exits_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("KANON_TOKEN", raising=False)
    token_file = tmp_path / "token"
    token_file.write_text("\n", encoding="utf-8")

    assert main([*STATUS, "--token-file", str(token_file)]) == 2

    assert "the file is empty" in capsys.readouterr().err


def test_a_missing_token_file_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([*STATUS, "--token-file", str(tmp_path / "absent")]) == 2

    assert "cannot read the token file" in capsys.readouterr().err


def test_there_is_no_option_that_takes_the_token_itself() -> None:
    with pytest.raises(SystemExit) as exited:
        main([*STATUS, "--token", TOKEN])

    assert exited.value.code == 2


def test_a_server_that_is_not_an_http_url_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KANON_TOKEN", TOKEN)

    assert main(["catalogue", "status", "example", "0.1", "--server", "kanon.test"]) == 2

    assert "--server must be an http:// or https:// URL" in capsys.readouterr().err


@pytest.mark.parametrize(
    "arguments",
    [
        ["--help"],
        ["catalogue", "--help"],
        ["catalogue", "push", "--help"],
        ["catalogue", "status", "--help"],
    ],
)
def test_the_token_never_appears_in_help(
    arguments: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KANON_TOKEN", TOKEN)

    with pytest.raises(SystemExit):
        main(arguments)

    captured = capsys.readouterr()
    assert "usage: kanon" in captured.out
    assert TOKEN not in captured.out + captured.err


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(403, content=error_reply("scope_required", "This token lacks a scope.")),
        httpx.Response(401, content=error_reply("unauthenticated", "A valid token is required.")),
        httpx.Response(500, content=b"Internal Server Error"),
        httpx.Response(200, content=b"{}"),
        httpx.ConnectError("connection refused"),
        httpx.ReadTimeout("timed out"),
    ],
    ids=["403", "401", "500", "unreadable", "unreachable", "timeout"],
)
def test_the_token_never_appears_in_error_messages(
    reply: httpx.Response | Exception,
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN, encoding="utf-8")
    monkeypatch.setenv("KANON_TOKEN", TOKEN)

    for arguments in ([], ["--token-file", str(token_file)]):
        respx_mock.get(VALIDATION).mock(side_effect=[reply])
        assert main([*STATUS, *arguments]) == 3

    captured = capsys.readouterr()
    assert captured.err.count("kanon: ") == 2
    assert TOKEN not in captured.out + captured.err


@pytest.mark.parametrize("command", ["status", "push"])
def test_plain_http_to_another_host_exits_2_and_sends_nothing(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    monkeypatch.setenv("KANON_TOKEN", TOKEN)
    target = ["example", "0.1"] if command == "status" else [str(MINIMAL)]

    exit_code = main(["catalogue", command, *target, "--server", "http://example.org"])

    assert exit_code == 2
    assert not respx_mock.calls
    error = capsys.readouterr().err
    assert "plain http://" in error
    assert TOKEN not in error


@pytest.mark.parametrize(
    "server", ["http://localhost:8000", "http://127.0.0.1:8000", "http://[::1]:8000"]
)
def test_plain_http_to_this_machine_is_accepted(
    respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, server: str
) -> None:
    monkeypatch.setenv("KANON_TOKEN", TOKEN)
    path = "/api/v1/catalogue/versions/example/0.1/validation"
    route = respx_mock.get(f"{server}{path}").respond(
        404, content=error_reply("not_found", "Not found.")
    )

    main(["catalogue", "status", "example", "0.1", "--server", server])

    assert route.called
