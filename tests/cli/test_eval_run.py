"""`kanon eval run`: start an evaluation, wait for it, print its figures as Markdown."""

from uuid import UUID

import httpx
import pytest
import respx

from kanon.accounts.permissions import Scope
from kanon.cli import evaluation
from kanon.cli.main import main
from kanon.evaluation.models import EvaluationRun
from kanon.evaluation.runner import evaluate
from kanon_catalogue import wire
from tests.cli.server import SERVER, TOKEN, error_reply, forward_to_django
from tests.evaluation.test_runner import frozen_set
from tests.factories import make_api_token

GOLD_SET = UUID("11111111-1111-4111-8111-111111111111")
RUN = UUID("22222222-2222-4222-8222-222222222222")
API = f"{SERVER}/api/v1/evaluation"
COMMAND = ["eval", "run", "--gold-set", str(GOLD_SET), "--server", SERVER]


@pytest.fixture(autouse=True)
def _token_and_no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KANON_TOKEN", TOKEN)
    monkeypatch.setattr(evaluation, "POLL_SECONDS", 0)


def figures(gold_pairs: int, requirements: int, found: int, micro: float | None) -> wire.Figures:
    at = wire.FiguresAtK(
        k=5, found=found, recall_micro=micro, recall_macro=micro, reciprocal_rank=micro
    )
    return wire.Figures(gold_pairs=gold_pairs, requirements=requirements, at=[at])


def language(code: str | None, documents: int, measured: wire.Figures) -> wire.LanguageFigures:
    return wire.LanguageFigures(language=code, documents=documents, **dict(measured))


def results(
    documents_deleted: int = 0, floor: float | None = None, importer: str | None = None
) -> wire.EvaluationResults:
    return wire.EvaluationResults(
        provenance=wire.EvaluationProvenance(
            catalogue_framework="example",
            catalogue_version="0.1",
            catalogue_hash="a" * 64,
            catalogue_withdrawn=floor is not None,
            embedding_model="embedder",
            space_fingerprint="b" * 64,
            rerank_model=None if floor is None else "reranker",
            rerank_model_declared=floor is not None,
            floor_score=floor,
            parameters={"rerank_pool": 30, "k_per_query": 20},
            kanon_version="0.1.0",
            labels_imported_by=importer,
        ),
        metrics=wire.EvaluationMetrics(
            documents=3,
            documents_deleted=documents_deleted,
            requirements=12,
            labellers=2,
            overall=figures(4, 3, 3, 0.75),
            languages=[language("bg", 2, figures(4, 3, 3, 0.75)), language(None, 1, NOTHING)],
            calibration=wire.Calibration(gold_pairs_retrieved=0, others_retrieved=0, floors=[]),
        ),
    )


NOTHING = figures(0, 0, 0, None)


def reply(
    state: wire.EvaluationState,
    measured: wire.EvaluationResults | None = None,
    failure_reason: str = "",
) -> httpx.Response:
    run = wire.EvaluationRun(
        id=RUN,
        gold_set="Corpus",
        state=state,
        failure_reason=failure_reason,
        page=f"/evaluation/runs/{RUN}/",
        results=measured,
    )
    return httpx.Response(200, content=run.model_dump_json())


def test_the_command_waits_and_prints_the_table_and_what_produced_it(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    respx_mock.post(f"{API}/gold-sets/{GOLD_SET}/runs").mock(
        return_value=reply(wire.EvaluationState.QUEUED)
    )
    respx_mock.get(f"{API}/runs/{RUN}").mock(
        side_effect=[
            reply(wire.EvaluationState.RUNNING),
            reply(wire.EvaluationState.READY, results()),
        ]
    )

    assert main(COMMAND) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[:7] == [
        "# Evaluation: Corpus",
        "",
        "| Document language | Documents | Requirements | Requirements with a gold pair "
        "| Gold pairs | Found in the top 5 | Recall at 5 (micro) | Recall at 5 (macro) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        "| All: bg, not set | 3 | 12 | 3 | 4 | 3 | 0.750 | 0.750 |",
        "| bg | 2 | 12 | 3 | 4 | 3 | 0.750 | 0.750 |",
        "| not set | 1 | 12 | 0 | 0 | 0 | not defined | not defined |",
    ]
    assert "at least one labeller marked" in lines[8]
    assert "Labellers: 2." in lines[8]
    assert lines[10] == (
        f"Produced by: catalogue example 0.1 (hash {'a' * 64}), no national layer; embedding model "
        f"embedder (space {'b' * 64}); rerank model none; floor score none; k_per_query=20, "
        "rerank_pool=30; Kanon 0.1.0."
    )


def test_a_deleted_document_a_floor_and_a_declared_reranker_are_said(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    respx_mock.post(f"{API}/gold-sets/{GOLD_SET}/runs").mock(
        return_value=reply(wire.EvaluationState.READY, results(documents_deleted=2, floor=0.8))
    )

    assert main(COMMAND) == 0

    out = capsys.readouterr().out
    assert "**Not the whole gold set:** 2 of its 5 documents were deleted" in out
    assert "reranker (name declared by the operator); floor score 0.80;" in out
    assert f"(hash {'a' * 64}, withdrawn)" in out


def test_the_table_says_who_imported_the_labels(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    respx_mock.post(f"{API}/gold-sets/{GOLD_SET}/runs").mock(
        return_value=reply(wire.EvaluationState.READY, results(importer="Ada Example"))
    )

    assert main(COMMAND) == 0

    assert (
        "Produced by: labels imported from a file by Ada Example; catalogue example 0.1"
        in capsys.readouterr().out
    )


def test_a_failed_evaluation_prints_its_reason_and_exits_3(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    respx_mock.post(f"{API}/gold-sets/{GOLD_SET}/runs").mock(
        return_value=reply(wire.EvaluationState.FAILED, failure_reason="No model answered.")
    )

    assert main(COMMAND) == 3

    captured = capsys.readouterr()
    assert (captured.out, captured.err) == (
        "",
        "kanon: the evaluation failed: No model answered.\n",
    )


def test_the_command_stops_waiting_and_says_where_the_results_will_be(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(evaluation, "WAIT_SECONDS", 0)
    respx_mock.post(f"{API}/gold-sets/{GOLD_SET}/runs").mock(
        return_value=reply(wire.EvaluationState.QUEUED)
    )

    assert main(COMMAND) == 3

    message = capsys.readouterr().err
    assert "still queued after 0 seconds" in message
    assert f"{SERVER}/evaluation/runs/{RUN}/" in message
    assert "do not start it again" in message


def test_an_unknown_gold_set_exits_3(
    respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str]
) -> None:
    respx_mock.post(f"{API}/gold-sets/{GOLD_SET}/runs").respond(
        404, content=error_reply("not_found", "Not found.")
    )

    assert main(COMMAND) == 3

    assert "404 not_found" in capsys.readouterr().err


@pytest.mark.django_db
@pytest.mark.usefixtures("fake_models_without_rerank")
def test_one_command_prints_the_figures_of_a_kanon_server(
    respx_mock: respx.MockRouter,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gold_set, owner = frozen_set()
    issued = make_api_token(owner, [Scope.EVALUATION_RUN], gold_set.organisation)
    monkeypatch.setenv("KANON_TOKEN", issued.plaintext)

    def read(request: httpx.Request) -> httpx.Response:
        """The worker's part, done just before the CLI asks."""
        run = EvaluationRun.objects.for_organisation(gold_set.organisation).get()
        evaluate(run.pk, run.organisation_id)
        return forward_to_django(request)

    respx_mock.post(f"{API}/gold-sets/{gold_set.public_id}/runs").mock(
        side_effect=forward_to_django
    )
    respx_mock.get(url__startswith=f"{API}/runs/").mock(side_effect=read)

    assert main(["eval", "run", "--gold-set", str(gold_set.public_id), "--server", SERVER]) == 0

    out = capsys.readouterr().out
    assert "| All: not set | 2 | 2 | 1 | 1 | 1 | 1.000 | 1.000 |" in out
    assert "embedding model fake-embed" in out
    assert gold_set.catalogue_version.bundle_hash in out
