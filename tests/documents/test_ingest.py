"""Ingestion: a stored document becomes passages, or fails with a reason a person can act on."""

import hashlib
from io import BufferedReader, FileIO, StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DataError, IntegrityError, OperationalError, connection, transaction
from pytest_django import Settings

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.models import Organisation, User
from kanon.accounts.permissions import Role
from kanon.audit import actions
from kanon.audit.models import AuditEvent
from kanon.documents import storage
from kanon.documents.chunking import CHUNKER_VERSION, PassageDraft
from kanon.documents.errors import (
    DocumentNotFoundError,
    DuplicateDocumentError,
    NotRetryableError,
    PassageSpanError,
)
from kanon.documents.models import Document, DocumentState, Passage, PassageGeneration
from kanon.documents.parsing import timed
from kanon.documents.parsing.blocks import BlockKind, ParsedBlock
from kanon.documents.parsing.markdown import MarkdownParser
from kanon.documents.parsing.registry import parser_for
from kanon.documents.selectors import INGEST_TASK, passages_of_document
from kanon.documents.services import ingest as ingest_service
from kanon.documents.services.ingest import ingest, reingest_organisation, retry_ingestion
from kanon.documents.spans import full_text, spans_of
from kanon.documents.tasks import ingest_document
from tests.documents.parsing.documents import write_pdf
from tests.factories import make_document, make_member, make_organisation, make_passage
from tests.worker import (
    queued_jobs,
    run_queued_jobs,
    start_on_dead_worker,
    start_on_live_worker,
)

POLICY_MARKDOWN = (Path(__file__).parent / "parsing" / "policy.md").read_bytes()
NO_TEXT_LAYER_MESSAGE = "The PDF has no text layer"


def owner_and_document(
    content: bytes = POLICY_MARKDOWN, name: str = "policy.md"
) -> tuple[User, Document]:
    organisation = make_organisation()
    owner = make_member(organisation, Role.OWNER)
    return owner, make_document(organisation, owner, name=name, content=content)


def passages_of(document: Document) -> list[Passage]:
    """The passages of the document's current generation, as its page shows them."""
    return list(passages_of_document(document))


def no_text_pdf(tmp_path: Path) -> bytes:
    return write_pdf(tmp_path / "scan.pdf", [[(760, "p. 1")], []]).read_bytes()


def ingested(document: Document) -> Document:
    ingest(document.pk, document.organisation_id)
    document.refresh_from_db()
    return document


@pytest.mark.django_db
def test_ingestion_stores_the_passages_in_order_and_marks_the_document_ready() -> None:
    _, document = owner_and_document()

    document = ingested(document)
    passages = passages_of(document)

    assert (document.state, document.chunker_version) == (DocumentState.READY, CHUNKER_VERSION)
    assert [passage.ordinal for passage in passages] == list(range(1, len(passages) + 1))
    assert passages[0].text.startswith("Backup policy\nThis policy applies")
    assert passages[0].locator == {
        "page_start": None,
        "page_end": None,
        "heading_path": ["Backup policy"],
    }
    assert {tuple(passage.locator["heading_path"]) for passage in passages} >= {
        ("Backup policy", "Scope", "Restore testing", "Quarterly tests"),
        ("Backup policy", "Retention"),
    }


@pytest.mark.django_db
def test_passage_offsets_slice_the_full_text_to_the_passage_text() -> None:
    _, document = owner_and_document()
    path = storage.path_of(document.organisation, document.storage_name)
    text = full_text(parser_for(document.media_type).parse(path.read_bytes()))

    passages = passages_of(ingested(document))

    assert len(passages) > 1
    for passage in passages:
        # The passage joins blocks with one line break, the full text with a blank line; the
        # words and their order are the same.
        assert text[passage.char_start : passage.char_end].split() == passage.text.split()
    assert passages[0].char_start == 0
    assert passages[-1].char_end == len(text.rstrip())


@pytest.mark.django_db
def test_ingesting_twice_gives_the_same_passages() -> None:
    _, document = owner_and_document()

    first = [
        (p.ordinal, p.text, p.locator, p.char_start, p.char_end, p.text_hash)
        for p in passages_of(ingested(document))
    ]
    second = [
        (p.ordinal, p.text, p.locator, p.char_start, p.char_end, p.text_hash)
        for p in passages_of(ingested(document))
    ]

    assert first == second
    assert Passage.objects.for_organisation(document.organisation).count() == len(first)


@pytest.mark.django_db
def test_a_pdf_without_text_ends_failed_with_the_ocr_message(tmp_path: Path) -> None:
    _, document = owner_and_document(no_text_pdf(tmp_path), "scan.pdf")

    document = ingested(document)

    assert document.state == DocumentState.FAILED
    assert document.failure_reason.startswith(NO_TEXT_LAYER_MESSAGE)
    assert "does not read text from images" in document.failure_reason
    assert passages_of(document) == []


@pytest.mark.django_db
def test_a_document_whose_stored_file_is_gone_ends_failed_and_says_so() -> None:
    _, document = owner_and_document()
    storage.remove(document.organisation, document.storage_name)

    document = ingested(document)

    assert document.state == DocumentState.FAILED
    assert document.failure_reason == "The stored file of this document is missing."


@pytest.mark.django_db
def test_a_parse_that_outlasts_the_timeout_is_stopped_and_the_document_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, document = owner_and_document()
    # Shorter than a child process takes to start, so the parse cannot finish in time.
    monkeypatch.setattr(ingest_service, "PARSE_TIMEOUT_SECONDS", 0.001)

    document = ingested(document)

    assert document.state == DocumentState.FAILED
    assert document.failure_reason.startswith("Reading the file took longer than")


@pytest.mark.django_db
def test_a_document_that_needs_more_than_the_memory_limit_fails_and_says_so(
    settings: Settings,
) -> None:
    settings.KANON_PARSE_MEMORY_LIMIT_BYTES = 512 * 1024 * 1024
    # One long Markdown table: under 1 MB on disk, well over 512 MiB once parsed.
    table = b"| a |\n| - |\n" + b"a\n" * 500_000
    _, document = owner_and_document(table, "table.md")

    document = ingested(document)

    assert document.state == DocumentState.FAILED
    assert document.failure_reason.startswith("Reading the file needed more than 512.0")
    assert "Split the document into smaller files" in document.failure_reason


def passage_rows(document: Document) -> list[dict[str, object]]:
    """Every passage row of the document, of every generation, as the database holds it."""
    rows = (
        Passage.objects.for_organisation(document.organisation)
        .filter(document=document)
        .order_by("pk")
        .values()
    )
    return [dict(row) for row in rows]


def reading_failures(document: Document) -> list[AuditEvent]:
    return list(
        AuditEvent.objects.filter(
            action=actions.DOCUMENT_READING_FAILED, target_id=str(document.pk)
        )
    )


@pytest.mark.django_db
def test_a_failed_reading_again_keeps_the_generation_and_the_document_ready() -> None:
    _, document = owner_and_document()
    generation = ingested(document).generation
    before = passage_rows(document)
    storage.remove(document.organisation, document.storage_name)

    document = ingested(document)

    assert (document.state, document.generation) == (DocumentState.READY, generation)
    assert document.failure_reason == "The stored file of this document is missing."
    assert passage_rows(document) == before
    (event,) = reading_failures(document)
    assert event.data == {
        "reason": "The stored file of this document is missing.",
        "chunker_version": CHUNKER_VERSION,
        "parser_version": MarkdownParser.version,
    }


@pytest.mark.django_db
def test_a_first_reading_that_fails_leaves_the_document_failed_without_a_generation() -> None:
    _, document = owner_and_document()
    storage.remove(document.organisation, document.storage_name)

    document = ingested(document)

    assert (document.state, document.generation) == (DocumentState.FAILED, None)
    assert passage_rows(document) == []
    assert reading_failures(document) == []


@pytest.mark.django_db
def test_the_task_refuses_a_document_of_another_organisation() -> None:
    _, theirs = owner_and_document()
    other = make_organisation()
    make_passage(theirs, ordinal=7, text="Their passage.")

    with pytest.raises(DocumentNotFoundError):
        ingest_document(document_id=theirs.pk, organisation_id=other.pk)

    theirs.refresh_from_db()
    assert theirs.state == DocumentState.UPLOADED
    assert [row["text"] for row in passage_rows(theirs)] == ["Their passage."]
    assert not Passage.objects.for_organisation(other).exists()


@pytest.mark.django_db
def test_upload_queues_one_ingestion_job_for_the_document() -> None:
    _, document = owner_and_document()

    (job,) = queued_jobs(INGEST_TASK)

    assert job.args == {"document_id": document.pk, "organisation_id": document.organisation_id}
    assert job.status == "todo"


@pytest.mark.django_db
def test_a_refused_upload_queues_no_job() -> None:
    owner, document = owner_and_document()

    with pytest.raises(DuplicateDocumentError):
        make_document(document.organisation, owner, content=POLICY_MARKDOWN)

    assert len(queued_jobs(INGEST_TASK)) == 1


@pytest.mark.usefixtures("committed_db")
def test_upload_and_the_worker_together_make_passages() -> None:
    _, document = owner_and_document()

    run_queued_jobs()

    document.refresh_from_db()
    assert document.state == DocumentState.READY
    assert passages_of(document)
    assert [job.status for job in queued_jobs(INGEST_TASK)] == ["succeeded"]


@pytest.mark.usefixtures("committed_db")
def test_a_database_error_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    owner_and_document()

    def database_down(*_args: object) -> None:
        raise OperationalError

    monkeypatch.setattr(ingest_service, "chunk", database_down)
    run_queued_jobs()

    (job,) = queued_jobs(INGEST_TASK)
    # Waiting to run again after the backoff, rather than failed.
    assert (job.status, job.attempts) == ("todo", 1)


@pytest.mark.usefixtures("committed_db")
def test_a_file_that_cannot_be_read_is_not_retried(tmp_path: Path) -> None:
    _, document = owner_and_document(no_text_pdf(tmp_path), "scan.pdf")

    run_queued_jobs()

    document.refresh_from_db()
    assert document.state == DocumentState.FAILED
    assert [job.status for job in queued_jobs(INGEST_TASK)] == ["succeeded"]


@pytest.mark.usefixtures("committed_db")
def test_a_defect_in_kanon_fails_the_document_and_the_job(monkeypatch: pytest.MonkeyPatch) -> None:
    _, document = owner_and_document()

    def defect(*_args: object) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr(ingest_service, "chunk", defect)
    run_queued_jobs()

    document.refresh_from_db()
    assert document.state == DocumentState.FAILED
    assert "a fault in Kanon itself" in document.failure_reason
    assert [job.status for job in queued_jobs(INGEST_TASK)] == ["failed"]


@pytest.mark.django_db
def test_retry_queues_a_failed_document_again(tmp_path: Path) -> None:
    owner, document = owner_and_document(no_text_pdf(tmp_path), "scan.pdf")
    document = ingested(document)

    retry_ingestion(document, owner)

    document.refresh_from_db()
    assert (document.state, document.failure_reason) == (DocumentState.UPLOADED, "")
    assert len(queued_jobs(INGEST_TASK)) == 2


@pytest.mark.django_db
def test_retry_of_a_document_that_has_not_failed_is_refused() -> None:
    owner, document = owner_and_document()

    with pytest.raises(NotRetryableError):
        retry_ingestion(document, owner)

    assert len(queued_jobs(INGEST_TASK)) == 1


@pytest.mark.django_db
def test_a_viewer_cannot_retry(tmp_path: Path) -> None:
    _, document = owner_and_document(no_text_pdf(tmp_path), "scan.pdf")
    document = ingested(document)
    viewer = make_member(document.organisation, Role.VIEWER)

    with pytest.raises(CapabilityRequiredError):
        retry_ingestion(document, viewer)

    assert len(queued_jobs(INGEST_TASK)) == 1


@pytest.mark.django_db
def test_a_reading_stopped_by_a_dead_worker_can_be_retried() -> None:
    owner, document = owner_and_document()
    document.mark_parsing()
    (job,) = queued_jobs(INGEST_TASK)
    start_on_dead_worker(job)

    retry_ingestion(document, owner)

    document.refresh_from_db()
    assert document.state == DocumentState.UPLOADED
    assert [job.status for job in queued_jobs(INGEST_TASK)] == ["doing", "todo"]


@pytest.mark.django_db
def test_a_reading_whose_job_gave_up_can_be_retried() -> None:
    owner, document = owner_and_document()
    document.mark_parsing()
    with connection.cursor() as cursor:
        cursor.execute("UPDATE procrastinate_jobs SET status = 'failed'")

    retry_ingestion(document, owner)

    assert [job.status for job in queued_jobs(INGEST_TASK)] == ["failed", "todo"]


@pytest.mark.django_db
def test_a_reading_running_on_a_live_worker_cannot_be_retried() -> None:
    owner, document = owner_and_document()
    document.mark_parsing()
    (job,) = queued_jobs(INGEST_TASK)
    start_on_live_worker(job)

    with pytest.raises(NotRetryableError):
        retry_ingestion(document, owner)

    assert len(queued_jobs(INGEST_TASK)) == 1


@pytest.mark.django_db
def test_reingesting_a_ready_document_keeps_its_passages_until_the_new_reading() -> None:
    _, document = owner_and_document()
    before = passages_of(ingested(document))

    reingest_organisation(document.organisation.slug)

    document.refresh_from_db()
    assert (document.state, document.chunker_version) == (DocumentState.UPLOADED, CHUNKER_VERSION)
    assert passages_of(document) == before


def passage_ids(document: Document) -> list[int]:
    return [passage.pk for passage in passages_of(document)]


@pytest.mark.usefixtures("committed_db")
def test_reingest_of_an_unchanged_document_keeps_its_passage_ids() -> None:
    _, document = owner_and_document()
    run_queued_jobs()
    document.refresh_from_db()
    before = passage_ids(document)

    call_command("reingest", "--organisation", document.organisation.slug, stdout=StringIO())
    run_queued_jobs()

    document.refresh_from_db()
    assert (document.state, document.chunker_version) == (DocumentState.READY, CHUNKER_VERSION)
    assert before
    assert passage_ids(document) == before


@pytest.mark.django_db
def test_a_new_chunker_version_adds_a_generation_and_keeps_every_earlier_passage_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, document = owner_and_document()
    before = passage_rows(ingested(document))
    monkeypatch.setattr(ingest_service, "CHUNKER_VERSION", "next")

    document = ingested(document)

    assert document.generation == PassageGeneration("next", MarkdownParser.version)
    rows = passage_rows(document)
    assert rows[: len(before)] == before
    added = rows[len(before) :]
    assert {row["chunker_version"] for row in added} == {"next"}
    assert [row["ordinal"] for row in added] == [row["ordinal"] for row in before]
    assert [passage.pk for passage in passages_of_document(document)] == [
        row["id"] for row in added
    ]


@pytest.mark.django_db
def test_a_new_parser_version_adds_a_generation_and_keeps_every_earlier_passage_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, document = owner_and_document()
    before = passage_rows(ingested(document))
    monkeypatch.setattr(MarkdownParser, "version", "next")

    document = ingested(document)

    assert document.generation == PassageGeneration(CHUNKER_VERSION, "next")
    rows = passage_rows(document)
    assert rows[: len(before)] == before
    assert {row["parser_version"] for row in rows[len(before) :]} == {"next"}
    assert len(rows) == 2 * len(before)


@pytest.mark.django_db
def test_a_failed_reading_under_a_new_chunker_version_changes_no_passage_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, document = owner_and_document()
    generation = ingested(document).generation
    before = passage_rows(document)
    monkeypatch.setattr(ingest_service, "CHUNKER_VERSION", "next")
    monkeypatch.setattr(ingest_service, "PARSE_TIMEOUT_SECONDS", 0.001)

    document = ingested(document)

    assert (document.state, document.generation) == (DocumentState.READY, generation)
    assert document.failure_reason.startswith("Reading the file took longer than")
    assert passage_rows(document) == before
    assert len(reading_failures(document)) == 1


@pytest.mark.usefixtures("committed_db")
def test_a_defect_while_reading_again_keeps_the_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, document = owner_and_document()
    run_queued_jobs()
    document.refresh_from_db()
    generation, before = document.generation, passage_rows(document)

    def defect(*_args: object) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr(ingest_service, "CHUNKER_VERSION", "next")
    monkeypatch.setattr(ingest_service, "chunk", defect)
    reingest_organisation(document.organisation.slug)
    run_queued_jobs()

    document.refresh_from_db()
    assert (document.state, document.generation) == (DocumentState.READY, generation)
    assert "a fault in Kanon itself" in document.failure_reason
    assert passage_rows(document) == before
    assert [job.status for job in queued_jobs(INGEST_TASK)] == ["succeeded", "failed"]


@pytest.mark.django_db
def test_a_document_whose_reading_again_failed_can_be_retried_and_the_note_goes() -> None:
    owner, document = owner_and_document()
    before = passage_ids(ingested(document))
    ingest_service.record_failure(document.pk, document.organisation_id, "It failed.")
    document.refresh_from_db()

    retry_ingestion(document, owner)
    document = ingested(document)

    assert (document.state, document.failure_reason) == (DocumentState.READY, "")
    assert passage_ids(document) == before
    assert len(queued_jobs(INGEST_TASK)) == 2


@pytest.mark.django_db
def test_a_reading_returns_to_a_generation_already_stored_without_storing_it_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, document = owner_and_document()
    first = passage_ids(ingested(document))
    monkeypatch.setattr(ingest_service, "CHUNKER_VERSION", "next")
    ingested(document)
    monkeypatch.undo()

    document = ingested(document)

    assert document.generation == PassageGeneration(CHUNKER_VERSION, MarkdownParser.version)
    assert passage_ids(document) == first
    assert len(passage_rows(document)) == 2 * len(first)


ALTERED = b"# Changed\n\nThe file on disk is not the one uploaded.\n"
ALTERED_MESSAGE = "The stored file of this document no longer matches the file that was uploaded"


def alter_stored_file(document: Document) -> None:
    storage.path_of(document.organisation, document.storage_name).write_bytes(ALTERED)


@pytest.mark.django_db
def test_a_stored_file_that_no_longer_has_its_upload_hash_fails_a_first_reading() -> None:
    _, document = owner_and_document()
    alter_stored_file(document)

    document = ingested(document)

    assert (document.state, document.generation) == (DocumentState.FAILED, None)
    assert document.failure_reason.startswith(ALTERED_MESSAGE)
    assert passage_rows(document) == []
    (event,) = AuditEvent.objects.filter(action=actions.DOCUMENT_FILE_ALTERED)
    assert (event.actor, event.target_id) == (None, str(document.pk))
    assert event.data == {
        "sha256": document.sha256,
        "stored_sha256": hashlib.sha256(ALTERED).hexdigest(),
        "use": "ingestion",
    }


@pytest.mark.django_db
def test_an_altered_stored_file_leaves_the_generation_cut_from_the_uploaded_file() -> None:
    _, document = owner_and_document()
    generation = ingested(document).generation
    before = passage_rows(document)
    alter_stored_file(document)

    document = ingested(document)

    assert (document.state, document.generation) == (DocumentState.READY, generation)
    assert document.failure_reason.startswith(ALTERED_MESSAGE)
    assert passage_rows(document) == before
    assert AuditEvent.objects.filter(action=actions.DOCUMENT_FILE_ALTERED).count() == 1
    (failure,) = reading_failures(document)
    assert str(failure.data["reason"]).startswith(ALTERED_MESSAGE)


@pytest.mark.django_db
def test_a_stored_file_larger_than_the_upload_is_refused_without_reading_it_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, document = owner_and_document()
    larger = 64 * (document.size_bytes + 1)
    path = storage.path_of(document.organisation, document.storage_name)
    path.write_bytes(b"a" * larger)
    lengths_read: list[int] = []

    class CountedReader(BufferedReader):
        def read(self, size: int | None = -1, /) -> bytes:
            content = super().read(size)
            lengths_read.append(len(content))
            return content

    monkeypatch.setattr(storage, "open_stored", lambda *_names: CountedReader(FileIO(path)))

    document = ingested(document)

    assert document.state == DocumentState.FAILED
    assert document.failure_reason.startswith(ALTERED_MESSAGE)
    assert sum(lengths_read) == document.size_bytes + 1
    (event,) = AuditEvent.objects.filter(action=actions.DOCUMENT_FILE_ALTERED)
    assert event.data == {
        "sha256": document.sha256,
        "size_bytes": document.size_bytes,
        "stored_size_bytes": larger,
        "use": "ingestion",
    }


@pytest.mark.django_db
def test_a_file_replaced_after_its_hash_is_checked_is_not_what_is_parsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, document = owner_and_document()

    def replace_then_parse(
        media_type: str, content: bytes, timeout_seconds: float, memory_limit_bytes: int
    ) -> list[ParsedBlock]:
        alter_stored_file(document)
        return timed.parse_within(media_type, content, timeout_seconds, memory_limit_bytes)

    monkeypatch.setattr(ingest_service, "parse_within", replace_then_parse)

    document = ingested(document)

    assert document.state == DocumentState.READY
    texts = " ".join(passage.text for passage in passages_of(document))
    assert "This policy applies" in texts


@pytest.mark.usefixtures("committed_db")
def test_a_pdf_whose_text_holds_a_null_character_fails_with_a_reason_and_is_not_retried(
    tmp_path: Path,
) -> None:
    pdf = write_pdf(tmp_path / "nul.pdf", [[(760, "Backups are tested\x00 every month.")]])
    _, document = owner_and_document(pdf.read_bytes(), "nul.pdf")

    run_queued_jobs()

    document.refresh_from_db()
    assert document.state == DocumentState.FAILED
    assert document.failure_reason.startswith(
        "The text read from the file contains a null character"
    )
    assert passages_of(document) == []
    assert [job.status for job in queued_jobs(INGEST_TASK)] == ["succeeded"]


@pytest.mark.usefixtures("committed_db")
def test_a_database_error_a_retry_cannot_fix_fails_the_document_without_a_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, document = owner_and_document()

    def unstorable(*_args: object) -> None:
        raise DataError

    monkeypatch.setattr(ingest_service, "chunk", unstorable)
    run_queued_jobs()

    document.refresh_from_db()
    assert document.state == DocumentState.FAILED
    assert "a fault in Kanon itself" in document.failure_reason
    (job,) = queued_jobs(INGEST_TASK)
    assert (job.status, job.attempts) == ("failed", 1)


@pytest.mark.django_db
def test_the_database_refuses_a_failure_reason_on_a_document_waiting_to_be_read() -> None:
    _, document = owner_and_document()
    documents = Document.objects.for_organisation(document.organisation).filter(pk=document.pk)

    with pytest.raises(IntegrityError, match="reason_only_after"), transaction.atomic():
        documents.update(state=DocumentState.UPLOADED, failure_reason="Left over.")
    with pytest.raises(IntegrityError, match="reason_only_after"), transaction.atomic():
        documents.update(state=DocumentState.FAILED, failure_reason="")


@pytest.mark.django_db
def test_the_database_keeps_a_documents_generation_in_step_with_its_state() -> None:
    _, document = owner_and_document()
    documents = Document.objects.for_organisation(document.organisation).filter(pk=document.pk)

    with pytest.raises(IntegrityError, match="generation_matches_state"), transaction.atomic():
        documents.update(state=DocumentState.READY)
    with pytest.raises(IntegrityError, match="generation_matches_state"), transaction.atomic():
        documents.update(
            state=DocumentState.FAILED,
            failure_reason="No.",
            chunker_version="2",
            parser_version="1",
        )
    with pytest.raises(IntegrityError, match="generation_whole"), transaction.atomic():
        documents.update(chunker_version="2")


def owned_documents(organisation: Organisation, count: int) -> list[Document]:
    owner = make_member(organisation, Role.OWNER)
    return [make_document(organisation, owner) for _ in range(count)]


@pytest.mark.django_db
def test_reingest_queues_every_document_of_the_organisation_and_no_other() -> None:
    organisation = make_organisation()
    ours = owned_documents(organisation, 2)
    theirs = owned_documents(make_organisation(), 1)

    output = StringIO()

    call_command("reingest", "--organisation", organisation.slug, stdout=output)

    assert "Queued 2 documents" in output.getvalue()
    reingested = [job.args["document_id"] for job in queued_jobs(INGEST_TASK)][3:]
    assert sorted(reingested) == sorted(document.pk for document in ours)
    assert theirs[0].pk not in reingested


@pytest.mark.django_db
def test_the_reingest_command_names_an_unknown_organisation() -> None:
    with pytest.raises(CommandError, match="No organisation has the slug nowhere"):
        call_command("reingest", "--organisation", "nowhere")


def test_a_passage_that_does_not_continue_the_text_is_refused() -> None:
    blocks = [ParsedBlock("Backups are tested.", None, (), BlockKind.PARAGRAPH)]
    stray = PassageDraft(1, "Restores are tested.", (), None, None, "0" * 64)

    with pytest.raises(PassageSpanError):
        spans_of([stray], blocks)
