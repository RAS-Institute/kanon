"""The PDF of a gap report where its writes must be committed: a worker that died, and the reports
stored before Kanon kept a PDF."""

from pathlib import Path

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client

from kanon.accounts.permissions import Role
from kanon.reports.models import RenderingState
from kanon.reports.services import RENDER_PDF_TASK
from tests.factories import logged_in_member
from tests.reports.test_exporters import reports_url, reviewed_report
from tests.reports.test_pdf_rendering import ASK_AGAIN, ask_url, rendering_of
from tests.worker import queued_jobs, run_queued_jobs, start_on_dead_worker

pytestmark = pytest.mark.usefixtures("committed_db", "fake_models")


def test_asking_again_after_the_worker_died_queues_a_job_the_dead_one_does_not_block(
    client: Client, tmp_path: Path
) -> None:
    report = reviewed_report(tmp_path)
    (dead,) = queued_jobs(RENDER_PDF_TASK)
    start_on_dead_worker(dead)
    logged_in_member(client, report.organisation, Role.OWNER)

    assert ASK_AGAIN in client.get(reports_url(report.run)).content.decode()
    client.post(ask_url(report))
    client.post(ask_url(report))
    assert len(queued_jobs(RENDER_PDF_TASK)) == 2
    run_queued_jobs()

    assert rendering_of(report).state == RenderingState.READY


def test_the_migration_gives_a_report_issued_before_a_pdf_that_can_be_asked_for(
    tmp_path: Path,
) -> None:
    report = reviewed_report(tmp_path)
    executor = MigrationExecutor(connection)

    executor.migrate([("reports", "0001_initial")])
    executor.loader.build_graph()
    executor.migrate(executor.loader.graph.leaf_nodes())

    assert rendering_of(report).state == RenderingState.PENDING
