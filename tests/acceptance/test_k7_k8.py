"""K7 and K8 end to end through HTTP with the fake embedder: after a review, a reviewer
generates a gap report on the run's reports page and, once the worker has run, downloads it as
Markdown, PDF and JSON. Per requirement and per Member State of the run, each lists the status,
the accepted evidence and the evidence examples without any, and each names the versions and the
models behind it."""

import json
from io import BytesIO

import pytest
from django.test import Client
from django.urls import reverse
from pypdf import PdfReader

from kanon.matching.selectors import run_layers
from tests.acceptance.test_k4_proposals import ART1, INVENTORY, VISITORS, ranked_run
from tests.acceptance.test_k5_k6 import decide, proposal_of
from tests.worker import run_queued_jobs

UNCOVERED_EXAMPLE = "a register of systems with an owner named for each system"
PROVISION = "An operator keeps a list of its network and information systems"


@pytest.mark.usefixtures("committed_db", "fake_models_without_rerank")
def test_a_reviewer_downloads_the_gap_report_in_three_formats(client: Client) -> None:
    run, _ = ranked_run(client)
    decide(client, run, proposal_of(run, ART1, INVENTORY), verdict="accepted")
    decide(client, run, proposal_of(run, ART1, VISITORS), verdict="rejected")
    reports_page = reverse("reports:run", args=[run.public_id])

    assert (
        reports_page in client.get(reverse("matching:run", args=[run.public_id])).content.decode()
    )
    client.post(reverse("reports:generate", args=[run.public_id]))
    run_queued_jobs()
    page = client.get(reports_page)
    (report,) = page.context["reports"]
    files = {}
    for report_format in ("md", "pdf", "json"):
        address = reverse("reports:download", args=[report.public_id, report_format])
        assert address in page.content.decode()
        response = client.get(address)
        assert response.status_code == 200
        assert response["Content-Disposition"].startswith("attachment;")
        files[report_format] = response.content

    texts = {
        "md": files["md"].decode(),
        "pdf": " ".join(each.extract_text() for each in PdfReader(BytesIO(files["pdf"])).pages),
        "json": json.dumps(json.loads(files["json"])),
    }
    (layer,) = run_layers(run)
    for text in ("".join(each.split()) for each in texts.values()):
        for expected in (
            ART1,
            INVENTORY,
            UNCOVERED_EXAMPLE,
            PROVISION,
            layer.member_state,
            layer.version,
            layer.bundle_hash,
            run.catalogue_version.version,
            run.catalogue_version.bundle_hash,
            run.space.model_name,
        ):
            assert "".join(expected.split()) in text
        assert "".join(VISITORS.split()) not in text
    assert "**Coverage status:** Partial" in texts["md"]
    assert "Coverage status Partial" in " ".join(texts["pdf"].split())
    assert json.loads(files["json"])["requirements"][0]["status"] == "partial"
