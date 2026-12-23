"""A request body over the upload limit is refused before Django reads it."""

import io
from collections.abc import Callable
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.files.uploadhandler import TemporaryFileUploadHandler
from django.test import Client
from django.urls import reverse
from pytest_django import Settings

from kanon.accounts.permissions import Role
from kanon.config import wsgi
from kanon.web.middleware import REQUEST_BODY_MARGIN_BYTES
from tests.factories import make_member, make_organisation

UPLOAD_LIMIT = 1000


@pytest.fixture
def spooled(settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The size of each chunk Django writes to its temporary directory during the test.

    Every file part goes to that directory (no part is small enough to stay in memory), so a
    body that Django reads leaves a count here.
    """
    settings.KANON_UPLOAD_MAX_BYTES = UPLOAD_LIMIT
    settings.FILE_UPLOAD_MAX_MEMORY_SIZE = 0
    settings.FILE_UPLOAD_TEMP_DIR = tmp_path / "spool"
    settings.FILE_UPLOAD_TEMP_DIR.mkdir()
    chunks: list[int] = []
    receive = TemporaryFileUploadHandler.receive_data_chunk

    def counting(handler: TemporaryFileUploadHandler, raw_data: bytes, start: int) -> object:
        chunks.append(len(raw_data))
        return receive(handler, raw_data, start)

    monkeypatch.setattr(TemporaryFileUploadHandler, "receive_data_chunk", counting)
    return chunks


def logged_in_owner(client: Client) -> None:
    organisation = make_organisation()
    client.force_login(make_member(organisation, Role.OWNER))
    client.post(reverse("accounts:switch-organisation", args=[organisation.public_id]))


def markdown_upload(size: int) -> dict[str, object]:
    return {"chosen_files": SimpleUploadedFile("big.md", b"a" * size, "text/markdown")}


@pytest.mark.django_db
def test_an_oversized_upload_gets_413_and_nothing_is_written_to_the_temp_directory(
    client: Client, spooled: list[int], settings: Settings
) -> None:
    logged_in_owner(client)

    response = client.post(
        reverse("documents:upload"), markdown_upload(UPLOAD_LIMIT + REQUEST_BODY_MARGIN_BYTES)
    )

    assert response.status_code == 413
    assert spooled == []
    assert list(settings.FILE_UPLOAD_TEMP_DIR.iterdir()) == []


@pytest.mark.django_db
def test_an_upload_within_the_limit_is_read_as_before(client: Client, spooled: list[int]) -> None:
    logged_in_owner(client)

    response = client.post(reverse("documents:upload"), markdown_upload(UPLOAD_LIMIT))

    assert response.status_code == 302
    assert sum(spooled) == UPLOAD_LIMIT


@pytest.mark.django_db
def test_an_anonymous_oversized_post_gets_413_before_the_csrf_check_reads_it(
    spooled: list[int],
) -> None:
    client = Client(enforce_csrf_checks=True)

    response = client.post(
        reverse("accounts:login"), markdown_upload(UPLOAD_LIMIT + REQUEST_BODY_MARGIN_BYTES)
    )

    assert response.status_code == 413
    assert spooled == []


def test_a_malformed_content_length_is_read_as_django_reads_it(client: Client) -> None:
    response = client.get(reverse("web:home"), CONTENT_LENGTH="not a number")

    assert response.status_code == 200


class CountingStream(io.BytesIO):
    """A request body that counts the bytes anything reads from it."""

    def __init__(self, body: bytes) -> None:
        super().__init__(body)
        self.bytes_read = 0

    def read(self, size: int | None = -1, /) -> bytes:
        chunk = super().read(size)
        self.bytes_read += len(chunk)
        return chunk

    def readline(self, size: int | None = -1, /) -> bytes:
        line = super().readline(size)
        self.bytes_read += len(line)
        return line


@pytest.mark.django_db
def test_a_chunked_body_with_no_content_length_is_not_read_under_wsgi(
    spooled: list[int],
) -> None:
    boundary = "kanon-test-boundary"
    body = CountingStream(
        f'--{boundary}\r\nContent-Disposition: form-data; name="chosen_files"; '
        f'filename="big.md"\r\nContent-Type: text/markdown\r\n\r\n'.encode()
        + b"a" * (8 * UPLOAD_LIMIT + REQUEST_BODY_MARGIN_BYTES)
        + f"\r\n--{boundary}--\r\n".encode()
    )
    environ = {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": reverse("documents:upload"),
        "SERVER_NAME": "testserver",
        "SERVER_PORT": "80",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "CONTENT_TYPE": f"multipart/form-data; boundary={boundary}",
        "HTTP_TRANSFER_ENCODING": "chunked",
        "wsgi.input": body,
        "wsgi.url_scheme": "http",
        "wsgi.errors": io.StringIO(),
    }
    statuses: list[str] = []

    def start_response(
        status: str, _headers: list[tuple[str, str]], _exc_info: object = None
    ) -> Callable[[bytes], object]:
        statuses.append(status)
        return lambda _data: None

    wsgi.application(environ, start_response)

    assert statuses == ["403 Forbidden"]
    assert body.bytes_read == 0
    assert spooled == []
