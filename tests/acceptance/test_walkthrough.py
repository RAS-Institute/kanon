"""K1 to K8 in one go, through HTTP with a fake model: `tests/acceptance/story.py` says what
happens and what a person must then read. This module only gives the story a Kanon to talk to: the
WSGI application in this process, the CLI in front of it, and the worker run inline, as in the
other acceptance tests. `tests/stack/walkthrough.py` tells the same story to the production
image."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import respx

from kanon.cli.main import main
from kanon.config.wsgi import application
from tests.acceptance.story import (
    ADMINISTRATOR,
    REVIEWER,
    VALIDATOR,
    assess_documents,
    publish_catalogue,
)
from tests.acceptance.test_k4_proposals import sweep_embeddings
from tests.cli.server import SERVER, forward_to_django
from tests.factories import TEST_PASSWORD, make_user
from tests.worker import run_queued_jobs

ORIGIN = "https://testserver"


@dataclass
class KanonInProcess:
    monkeypatch: pytest.MonkeyPatch
    password: str = TEST_PASSWORD
    embedding_model: str = "fake-embed"

    def connect(self) -> httpx.Client:
        return httpx.Client(
            transport=httpx.WSGITransport(app=application),
            base_url=ORIGIN,
            headers={"Origin": ORIGIN},
        )

    def push(self, bundle: Path, token: str) -> None:
        self.monkeypatch.setenv("KANON_TOKEN", token)
        with respx.mock(base_url=SERVER) as server:
            server.route().mock(side_effect=forward_to_django)
            assert main(["catalogue", "push", str(bundle), "--server", SERVER]) == 0

    def embed_documents(self) -> None:
        sweep_embeddings()

    def wait_for[T](self, what: str, look: Callable[[], T | None]) -> T:
        run_queued_jobs()
        found = look()
        assert found is not None, f"the worker has no job left, and still no sign of {what}"
        return found


@pytest.mark.usefixtures("committed_db", "fake_models_without_rerank")
def test_an_organisation_gets_from_its_documents_to_a_gap_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_user(ADMINISTRATOR, password=TEST_PASSWORD, is_staff=True, is_superuser=True)
    make_user(VALIDATOR, password=TEST_PASSWORD, is_staff=True, is_validator=True)
    make_user(REVIEWER, password=TEST_PASSWORD)
    instance = KanonInProcess(monkeypatch)

    publish_catalogue(instance)
    left_behind = assess_documents(instance, "example-organisation")

    formats = [re.sub("[0-9a-f-]{36}", "…", path) for path in left_behind[-3:]]
    assert formats == ["/reports/…/md/", "/reports/…/json/", "/reports/…/pdf/"]
