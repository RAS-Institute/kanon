"""The two-organisation isolation test of every organisation-owned model (docs/ARCHITECTURE.md
section 5).

Maps each concrete subclass of `OrganisationScoped`, by model label, to the test that proves a
member of one organisation cannot see or change another's rows through any view, API route or
task: `"<path from the repository root>::<test function>"`. `tests/test_scoping_coverage.py`
fails while a scoped model is missing here or names a test that does not exist.
"""

ISOLATION_TESTS: dict[str, str] = {
    "documents.Document": (
        "tests/documents/test_views.py::test_member_of_one_organisation_cannot_reach_anothers_documents"
    ),
    # Passages are shown only through their document's pages (detail and the ingestion
    # fragment), which the same test covers; the ingestion task's refusal of another
    # organisation's document is tests/documents/test_ingest.py::
    # test_the_task_refuses_a_document_of_another_organisation.
    "documents.Passage": (
        "tests/documents/test_views.py::test_member_of_one_organisation_cannot_reach_anothers_documents"
    ),
    # Vectors are reached only through the embedding job and the progress selector, which the
    # start-run page reads; the job refuses another organisation's document and the selector
    # counts the organisation's own.
    "matching.PassageEmbedding": (
        "tests/matching/test_embedding.py::"
        "test_embedding_of_one_organisation_neither_reaches_nor_counts_anothers_passages"
    ),
    # Failures are reached through the start-run page, the action that embeds a document again and
    # the embedding job, which re-resolves the document in the organisation it names.
    "matching.EmbeddingFailure": (
        "tests/matching/test_embedding_failure.py::"
        "test_a_member_of_one_organisation_neither_sees_nor_clears_anothers_embedding_failure"
    ),
    # The documents a run reads are reached only through the run services and the assess job:
    # the test proves the job refuses another organisation's run, creating a run refuses
    # another organisation's document, and a run proposes only its own organisation's passages.
    "matching.RunDocument": (
        "tests/matching/test_assess.py::"
        "test_a_run_of_one_organisation_neither_reads_nor_reaches_anothers_documents"
    ),
    # Runs, their proposals and the decisions on them are reached through the review pages, which
    # the test covers route by route, and through the decide and manual-add services, which refuse
    # another organisation's proposal and passage. The services and the job are covered by
    # tests/matching/test_assess.py::
    # test_a_run_of_one_organisation_neither_reads_nor_reaches_anothers_documents.
    "matching.AssessmentRun": (
        "tests/matching/test_review.py::"
        "test_a_reviewer_of_one_organisation_neither_sees_nor_decides_on_anothers_run"
    ),
    "matching.Proposal": (
        "tests/matching/test_review.py::"
        "test_a_reviewer_of_one_organisation_neither_sees_nor_decides_on_anothers_run"
    ),
    "matching.Decision": (
        "tests/matching/test_review.py::"
        "test_a_reviewer_of_one_organisation_neither_sees_nor_decides_on_anothers_run"
    ),
    # Rationales are reached through their fragment and the explain route, and written by the
    # explain job, which re-resolves the proposal in the organisation it names.
    "matching.Rationale": (
        "tests/matching/test_rationale.py::"
        "test_a_member_of_one_organisation_neither_sees_nor_asks_for_anothers_rationale"
    ),
    # Reports are reached through their list, the generate action, the downloads and the API, which
    # the test covers route by route; the generate service's own refusal is
    # tests/reports/test_builder.py::
    # test_a_member_of_one_organisation_neither_generates_nor_finds_anothers_report.
    "reports.GapReport": (
        "tests/reports/test_exporters.py::"
        "test_a_member_of_one_organisation_reaches_no_report_of_another"
    ),
    # A report's PDF is reached through its download, the action that asks for it again, and the
    # job, which re-resolves the report in the organisation it names.
    "reports.PdfRendering": (
        "tests/reports/test_pdf_rendering.py::"
        "test_a_member_of_one_organisation_neither_gets_nor_asks_for_anothers_pdf"
    ),
    # Gold sets and everything in them are reached through the gold set pages, which the test
    # covers route by route, and the services, which refuse a person who is not a member; creating
    # and importing take only the organisation's own documents: tests/evaluation/
    # test_gold_sets.py::test_another_organisations_document_is_refused and test_transfer.py::
    # test_a_document_only_another_organisation_holds_is_reported_missing.
    "evaluation.GoldSet": (
        "tests/evaluation/test_gold_set_views.py::"
        "test_a_labeller_of_one_organisation_reaches_no_gold_set_of_another"
    ),
    "evaluation.GoldSetDocument": (
        "tests/evaluation/test_gold_set_views.py::"
        "test_a_labeller_of_one_organisation_reaches_no_gold_set_of_another"
    ),
    "evaluation.GoldLabel": (
        "tests/evaluation/test_gold_set_views.py::"
        "test_a_labeller_of_one_organisation_reaches_no_gold_set_of_another"
    ),
    "evaluation.GoldReading": (
        "tests/evaluation/test_gold_set_views.py::"
        "test_a_labeller_of_one_organisation_reaches_no_gold_set_of_another"
    ),
    # Evaluation runs are reached through the evaluation pages, which the test covers route by
    # route; the API and the job are covered by test_evaluation_api.py::
    # test_a_token_of_one_organisation_reaches_nothing_of_another and test_runner.py::
    # test_the_job_refuses_an_evaluation_of_another_organisation.
    "evaluation.EvaluationRun": (
        "tests/evaluation/test_evaluation_views.py::"
        "test_a_member_of_one_organisation_reaches_no_evaluation_of_another"
    ),
}
