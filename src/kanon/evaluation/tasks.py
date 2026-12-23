"""The worker's jobs for evaluation. The job takes ids, never model instances, and re-resolves them
(docs/ARCHITECTURE.md section 5), and runs with the audit origin `worker` declared
(`kanon.audit.origins`); the work itself is in `kanon.evaluation.runner`."""

from procrastinate.contrib.django import app

from kanon.audit.origins import Origin, declared_origin
from kanon.evaluation.errors import EvaluationRunNotFoundError
from kanon.evaluation.runner import (
    EVALUATE_TASK,
    evaluate,
    evaluation_failure_reason,
    record_evaluation_failure,
)
from kanon.matching.services.recover import recover_jobs


# Not retried: the gateway already retries each call within its limits, and `kanon eval run`
# waits for the run to end, so `failed` has to be an end. A person starts another evaluation.
@app.task(name=EVALUATE_TASK)
def evaluate_job(run_id: int, organisation_id: int) -> None:
    with declared_origin(Origin.WORKER):
        try:
            evaluate(run_id, organisation_id)
        except EvaluationRunNotFoundError:
            raise
        except Exception as error:
            # The task boundary (docs/ARCHITECTURE.md section 8): an error never leaves a run
            # `running` for ever; when the worker dies instead, the sweep recovers the job.
            # Re-raised, the error fails the job, and the worker logs it under the job's id.
            record_evaluation_failure(run_id, organisation_id, evaluation_failure_reason(error))
            raise


@app.periodic(cron="*/5 * * * *")
@app.task(name="evaluation.sweep")
def sweep_evaluations(timestamp: int) -> None:  # noqa: ARG001 -- Procrastinate passes each periodic job the time it was due
    """Take up again, or give up, the evaluations whose worker died."""
    with declared_origin(Origin.WORKER):
        recover_jobs(
            {
                EVALUATE_TASK: lambda args, reason: record_evaluation_failure(
                    args["run_id"], args["organisation_id"], reason
                )
            }
        )
