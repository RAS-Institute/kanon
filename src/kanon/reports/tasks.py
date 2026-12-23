"""The worker's job for reports. It takes ids, never model instances, and re-resolves them
(docs/ARCHITECTURE.md section 5), and runs with the audit origin `worker` declared
(`kanon.audit.origins`); the work itself is in `kanon.reports.services`."""

from procrastinate.contrib.django import app

from kanon.audit.origins import Origin, declared_origin
from kanon.reports.services import RENDER_PDF_TASK, record_pdf_failure, render_pdf


# Not retried: rendering has no provider that may come back, and a failure leaves the PDF
# `failed`, from which a person can ask for it again.
@app.task(name=RENDER_PDF_TASK)
def render_pdf_job(report_id: int, organisation_id: int) -> None:
    with declared_origin(Origin.WORKER):
        try:
            render_pdf(report_id, organisation_id)
        except Exception:
            # The task boundary (docs/ARCHITECTURE.md section 8): a PDF never stays `pending` for
            # ever after a fault. Re-raised, the error fails the job, and the worker logs it.
            record_pdf_failure(report_id, organisation_id)
            raise
