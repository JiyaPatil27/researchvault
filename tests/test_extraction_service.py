from contextlib import contextmanager
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

import pytest

from researchvault.extraction.exceptions import (
    PermanentExtractionError,
    RetryableExtractionError,
)
from researchvault.extraction.extractors.base import ExtractedPageContent
from researchvault.extraction.worker import ExtractionWorker, WorkerResult
from researchvault.models.extraction_enums import (
    ExtractionJobStatus,
    ExtractionOutcome,
    PageExtractionStatus,
)
from researchvault.models.extraction_job import normalize_extraction_config
from researchvault.models.page_extraction import PageExtraction
from researchvault.repositories.extraction_job_repository import (
    ExtractionJobRepository,
)
from researchvault.repositories.page_extraction_repository import (
    PageExtractionRepository,
)
from researchvault.services.extraction_service import (
    ExtractionService,
    ExtractionServiceResult,
    derive_outcome,
)

DOCUMENT_PATH = Path("/documents/sample.pdf")


# ---------------------------------------------------------
# Test doubles
# ---------------------------------------------------------

class FakeOpenedDocument:
    def __init__(self, page_count, outcomes=None):
        self.page_count = page_count
        self.outcomes = outcomes or {}
        self.extracted_pages = []
        self.closed = False

    def extract_page(self, page_number):
        self.extracted_pages.append(page_number)

        outcome = self.outcomes.get(page_number)

        if isinstance(outcome, Exception):
            raise outcome

        if outcome is not None:
            return outcome

        return ExtractedPageContent(
            text=f"Text of page {page_number}",
            method="fake_extractor",
        )


class FakeExtractor:
    """
    open_error_at controls where an opening failure surfaces:
    "call"  - open_document() itself raises
    "enter" - the context manager raises when entered
    """

    def __init__(
        self,
        page_count=3,
        outcomes=None,
        name="fake",
        version="1.0",
        open_error=None,
        open_error_at="enter",
        close_error=None,
    ):
        self.name = name
        self.version = version
        self.page_count = page_count
        self.outcomes = outcomes
        self.open_error = open_error
        self.open_error_at = open_error_at
        self.close_error = close_error
        self.opened_paths = []
        self.documents = []

    def open_document(self, path):
        self.opened_paths.append(path)

        if self.open_error is not None and self.open_error_at == "call":
            raise self.open_error

        return self._open()

    @contextmanager
    def _open(self):
        if self.open_error is not None:
            raise self.open_error

        document = FakeOpenedDocument(self.page_count, self.outcomes)
        self.documents.append(document)

        try:
            yield document
        finally:
            document.closed = True

            if self.close_error is not None:
                raise self.close_error


class RecordingWorker:
    """Stands in for the worker; never touches page records itself."""

    def __init__(self, result=None, error=None):
        self.result = result or WorkerResult(0, 0, 0, 0, 0)
        self.error = error
        self.calls = []

    def process_pages(self, job_id, document):
        self.calls.append((job_id, document))

        if self.error is not None:
            raise self.error

        return self.result


@pytest.fixture
def setup(extraction_db_path, extraction_content_id):
    job_repository = ExtractionJobRepository(extraction_db_path)
    page_repository = PageExtractionRepository(extraction_db_path)
    worker = ExtractionWorker(
        page_repository=page_repository,
        recovery_timeout=timedelta(minutes=5),
    )

    return SimpleNamespace(
        db_path=extraction_db_path,
        content_id=extraction_content_id,
        job_repository=job_repository,
        page_repository=page_repository,
        worker=worker,
        service=ExtractionService(job_repository, page_repository, worker),
        service_with=lambda w: ExtractionService(
            job_repository, page_repository, w
        ),
    )


def run(setup, extractor, **kwargs):
    service = kwargs.pop("service", setup.service)

    return service.run_extraction(
        setup.content_id,
        kwargs.pop("document_path", DOCUMENT_PATH),
        extractor,
        **kwargs,
    )


def run_config_hash(config_json):
    return normalize_extraction_config(json.loads(config_json))[1]


def get_job(setup, job_id):
    return setup.job_repository.get_job_by_id(job_id)


def get_pages(setup, job_id):
    return setup.page_repository.get_pages_by_job_id(job_id)


def count_rows(setup, table):
    with sqlite3.connect(setup.db_path) as conn:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# ---------------------------------------------------------
# Job creation and identity
# ---------------------------------------------------------

def test_creates_new_job(setup):
    extractor = FakeExtractor(page_count=3)

    result = run(setup, extractor)

    assert isinstance(result, ExtractionServiceResult)
    assert result.job.content_id == setup.content_id
    assert result.job.extractor_name == "fake"
    assert result.job.extractor_version == "1.0"
    assert result.job.config_json == "{}"
    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.job.total_pages == 3

    # The returned job is what was persisted.
    assert get_job(setup, result.job.id) == result.job
    assert count_rows(setup, "extraction_jobs") == 1


def test_document_is_opened_with_the_given_path(setup):
    extractor = FakeExtractor()

    run(setup, extractor, document_path=str(DOCUMENT_PATH))

    assert extractor.opened_paths == [DOCUMENT_PATH]


def test_reuses_existing_job_with_same_identity(setup, make_extraction_job):
    existing = setup.job_repository.create_or_get(
        make_extraction_job(
            extractor_name="fake",
            extractor_version="1.0",
            config_json="{}",
        )
    )

    result = run(setup, FakeExtractor())

    assert result.job.id == existing.id
    assert count_rows(setup, "extraction_jobs") == 1


def test_running_twice_reuses_the_same_job(setup):
    first = run(setup, FakeExtractor())
    second = run(setup, FakeExtractor())

    assert second.job.id == first.job.id
    assert count_rows(setup, "extraction_jobs") == 1
    assert count_rows(setup, "page_extractions") == 3


def test_different_extractor_version_creates_different_job(setup):
    first = run(setup, FakeExtractor(version="1.0"))
    second = run(setup, FakeExtractor(version="2.0"))

    assert second.job.id != first.job.id
    assert count_rows(setup, "extraction_jobs") == 2


def test_different_config_creates_different_job(setup):
    first = run(setup, FakeExtractor(), config_json="{}")
    second = run(setup, FakeExtractor(), config_json='{"dpi":300}')

    assert second.job.id != first.job.id
    assert second.job.config_json == '{"dpi":300}'
    assert count_rows(setup, "extraction_jobs") == 2


# ---------------------------------------------------------
# Page initialization
# ---------------------------------------------------------

def test_initializes_pending_records_for_every_page(setup):
    service = setup.service_with(RecordingWorker())

    result = run(setup, FakeExtractor(page_count=4), service=service)

    pages = get_pages(setup, result.job.id)

    assert [page.page_number for page in pages] == [1, 2, 3, 4]

    for page in pages:
        assert page.status == PageExtractionStatus.PENDING
        assert page.text is None
        assert page.attempt_count == 0


def test_initialization_preserves_existing_page_records(
    setup,
    make_extraction_job,
    make_page_extraction,
):
    job = setup.job_repository.create_or_get(
        make_extraction_job(extractor_name="fake", extractor_version="1.0", config_json="{}")
    )

    succeeded = setup.page_repository.create_or_get(
        make_page_extraction(
            job_id=job.id,
            page_number=1,
            status=PageExtractionStatus.SUCCEEDED,
            text="keep me",
            method="earlier_run",
            attempt_count=1,
        )
    )
    failed = setup.page_repository.create_or_get(
        make_page_extraction(
            job_id=job.id,
            page_number=2,
            status=PageExtractionStatus.PERMANENT_FAILURE,
            error_type="PermanentExtractionError",
            error_message="Corrupt page",
            attempt_count=1,
        )
    )

    service = setup.service_with(RecordingWorker())
    run(setup, FakeExtractor(page_count=3), service=service)

    pages = get_pages(setup, job.id)

    assert pages[0] == succeeded
    assert pages[1] == failed
    assert pages[2].page_number == 3
    assert pages[2].status == PageExtractionStatus.PENDING


def test_retry_with_real_worker_does_not_reprocess_finished_pages(
    setup,
    make_extraction_job,
    make_page_extraction,
):
    job = setup.job_repository.create_or_get(
        make_extraction_job(extractor_name="fake", extractor_version="1.0", config_json="{}")
    )

    succeeded = setup.page_repository.create_or_get(
        make_page_extraction(
            job_id=job.id,
            page_number=1,
            status=PageExtractionStatus.SUCCEEDED,
            text="keep me",
            method="earlier_run",
            attempt_count=1,
        )
    )
    failed = setup.page_repository.create_or_get(
        make_page_extraction(
            job_id=job.id,
            page_number=2,
            status=PageExtractionStatus.PERMANENT_FAILURE,
            error_type="PermanentExtractionError",
            error_message="Corrupt page",
            attempt_count=1,
        )
    )

    extractor = FakeExtractor(page_count=3)
    result = run(setup, extractor)

    pages = get_pages(setup, job.id)

    assert pages[0] == succeeded
    assert pages[1] == failed
    assert extractor.documents[0].extracted_pages == [3]
    assert result.worker_result.skipped_pages == 2
    assert result.outcome == ExtractionOutcome.PARTIAL_SUCCESS


def test_retryable_failures_are_retried_on_rerun(setup):
    first = run(
        setup,
        FakeExtractor(
            page_count=2,
            outcomes={2: RetryableExtractionError("Temporary glitch")},
        ),
    )

    assert first.outcome == ExtractionOutcome.PARTIAL_SUCCESS
    assert first.job.status == ExtractionJobStatus.COMPLETED

    second = run(setup, FakeExtractor(page_count=2))

    assert second.job.id == first.job.id
    assert second.outcome == ExtractionOutcome.SUCCESS
    assert second.worker_result.processed_pages == 1
    assert second.worker_result.skipped_pages == 1

    page_1, page_2 = get_pages(setup, first.job.id)

    assert page_1.attempt_count == 1
    assert page_2.attempt_count == 2
    assert page_2.status == PageExtractionStatus.SUCCEEDED


# ---------------------------------------------------------
# Outcomes
# ---------------------------------------------------------

def test_all_pages_extracted_is_success(setup):
    result = run(setup, FakeExtractor(page_count=3))

    assert result.outcome == ExtractionOutcome.SUCCESS
    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.worker_result == WorkerResult(
        processed_pages=3,
        succeeded_pages=3,
        retryable_failures=0,
        permanent_failures=0,
        skipped_pages=0,
    )


def test_some_usable_pages_is_partial_success(setup):
    result = run(
        setup,
        FakeExtractor(
            page_count=3,
            outcomes={2: PermanentExtractionError("Corrupt page")},
        ),
    )

    assert result.outcome == ExtractionOutcome.PARTIAL_SUCCESS
    assert result.job.status == ExtractionJobStatus.COMPLETED


def test_blank_page_among_text_pages_is_partial_success(setup):
    result = run(
        setup,
        FakeExtractor(
            page_count=2,
            outcomes={1: ExtractedPageContent(text="   \n", method="fake_extractor")},
        ),
    )

    assert result.outcome == ExtractionOutcome.PARTIAL_SUCCESS


def test_all_pages_failing_is_no_usable_text(setup):
    error = PermanentExtractionError("Corrupt page")

    result = run(
        setup,
        FakeExtractor(page_count=2, outcomes={1: error, 2: error}),
    )

    assert result.outcome == ExtractionOutcome.NO_USABLE_TEXT
    assert result.job.status == ExtractionJobStatus.COMPLETED


@pytest.mark.parametrize("text", ["", "   ", "\n\t \n", "\xa0"])
def test_whitespace_only_pages_are_no_usable_text(setup, text):
    blank = ExtractedPageContent(text=text, method="fake_extractor")

    result = run(
        setup,
        FakeExtractor(page_count=2, outcomes={1: blank, 2: blank}),
    )

    assert result.outcome == ExtractionOutcome.NO_USABLE_TEXT
    assert result.worker_result.succeeded_pages == 2


def test_empty_document_is_no_usable_text(setup):
    result = run(setup, FakeExtractor(page_count=0))

    assert result.outcome == ExtractionOutcome.NO_USABLE_TEXT
    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.job.total_pages == 0
    assert result.worker_result == WorkerResult(0, 0, 0, 0, 0)
    assert get_pages(setup, result.job.id) == []


def test_outcome_comes_from_persisted_pages_not_worker_counters(setup):
    # The worker claims three successes but persists nothing.
    worker = RecordingWorker(result=WorkerResult(3, 3, 0, 0, 0))
    service = setup.service_with(worker)

    result = run(setup, FakeExtractor(page_count=3), service=service)

    assert result.worker_result is worker.result
    assert result.worker_result.succeeded_pages == 3
    assert result.outcome == ExtractionOutcome.NO_USABLE_TEXT


def test_outcome_reflects_pages_persisted_despite_zero_counters(setup):
    class WritingWorker(RecordingWorker):
        def process_pages(self, job_id, document):
            page = setup.page_repository.get_page_by_number(job_id, 1)
            page.status = PageExtractionStatus.SUCCEEDED
            page.text = "Real text"
            page.method = "fake_extractor"
            setup.page_repository.update_page(page)

            return super().process_pages(job_id, document)

    service = setup.service_with(WritingWorker(result=WorkerResult(0, 0, 0, 0, 0)))

    result = run(setup, FakeExtractor(page_count=2), service=service)

    assert result.outcome == ExtractionOutcome.PARTIAL_SUCCESS


# ---------------------------------------------------------
# derive_outcome
# ---------------------------------------------------------

def test_derive_outcome_failed_job_is_failed(make_page_extraction):
    pages = [
        make_page_extraction(
            page_number=1,
            status=PageExtractionStatus.SUCCEEDED,
            text="text",
            method="m",
        )
    ]

    assert (
        derive_outcome(ExtractionJobStatus.FAILED, pages)
        == ExtractionOutcome.FAILED
    )


def test_derive_outcome_without_pages_is_no_usable_text():
    assert (
        derive_outcome(ExtractionJobStatus.COMPLETED, [])
        == ExtractionOutcome.NO_USABLE_TEXT
    )


def test_derive_outcome_succeeded_page_without_text_is_not_usable():
    page = PageExtraction(
        job_id=uuid4(),
        page_number=1,
        status=PageExtractionStatus.SUCCEEDED,
        text=None,
        method="m",
    )

    assert (
        derive_outcome(ExtractionJobStatus.COMPLETED, [page])
        == ExtractionOutcome.NO_USABLE_TEXT
    )


def test_derive_outcome_ignores_text_on_unsuccessful_pages():
    page = PageExtraction(
        job_id=uuid4(),
        page_number=1,
        status=PageExtractionStatus.NEEDS_OCR,
        text="stale text",
    )

    assert (
        derive_outcome(ExtractionJobStatus.COMPLETED, [page])
        == ExtractionOutcome.NO_USABLE_TEXT
    )


# ---------------------------------------------------------
# Document-opening failures
# ---------------------------------------------------------

@pytest.mark.parametrize("open_error_at", ["call", "enter"])
def test_open_failure_marks_job_failed_and_reraises_original(
    setup,
    open_error_at,
):
    error = OSError("Cannot open document")
    worker = RecordingWorker()
    service = setup.service_with(worker)
    extractor = FakeExtractor(open_error=error, open_error_at=open_error_at)

    with pytest.raises(OSError) as exc_info:
        run(setup, extractor, service=service)

    assert exc_info.value is error
    assert worker.calls == []

    job = setup.job_repository.get_job_by_identity(
        content_id=setup.content_id,
        extractor_name="fake",
        extractor_version="1.0",
        config_hash=run_config_hash("{}"),
    )

    assert job.status == ExtractionJobStatus.FAILED
    assert get_pages(setup, job.id) == []


def test_failed_job_can_be_retried_successfully(setup):
    with pytest.raises(OSError):
        run(setup, FakeExtractor(open_error=OSError("Cannot open document")))

    result = run(setup, FakeExtractor(page_count=2))

    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.outcome == ExtractionOutcome.SUCCESS
    assert count_rows(setup, "extraction_jobs") == 1


def test_failure_persisting_failed_status_propagates_with_original_as_context(
    setup,
    monkeypatch,
):
    open_error = OSError("Cannot open document")
    persistence_error = sqlite3.OperationalError("database is locked")

    def failing_update(job, connection=None):
        raise persistence_error

    monkeypatch.setattr(setup.job_repository, "update_job", failing_update)

    with pytest.raises(sqlite3.OperationalError) as exc_info:
        run(setup, FakeExtractor(open_error=open_error))

    assert exc_info.value is persistence_error
    assert exc_info.value.__context__ is open_error


def test_failed_status_not_persisted_raises_runtime_error(setup, monkeypatch):
    monkeypatch.setattr(
        setup.job_repository,
        "update_job",
        lambda job, connection=None: False,
    )

    with pytest.raises(RuntimeError, match="Could not persist extraction job"):
        run(setup, FakeExtractor(open_error=OSError("Cannot open document")))


# ---------------------------------------------------------
# Failures after the document is open
# ---------------------------------------------------------

def test_page_initialization_failure_does_not_complete_job(setup, monkeypatch):
    original = setup.page_repository.create_or_get
    error = sqlite3.OperationalError("disk I/O error")

    def failing_create_or_get(page, connection=None):
        if page.page_number == 3:
            raise error

        return original(page, connection=connection)

    monkeypatch.setattr(
        setup.page_repository,
        "create_or_get",
        failing_create_or_get,
    )

    worker = RecordingWorker()
    service = setup.service_with(worker)
    extractor = FakeExtractor(page_count=5)

    with pytest.raises(sqlite3.OperationalError) as exc_info:
        run(setup, extractor, service=service)

    assert exc_info.value is error
    assert worker.calls == []
    assert extractor.documents[0].closed

    job = setup.job_repository.get_job_by_identity(
        setup.content_id, "fake", "1.0", run_config_hash("{}")
    )

    assert job.status == ExtractionJobStatus.PROCESSING
    assert job.total_pages == 5

    # Initialization is all-or-nothing, so no partial page set is left behind.
    assert get_pages(setup, job.id) == []

    # A later retry completes normally.
    monkeypatch.undo()
    result = run(setup, FakeExtractor(page_count=5))

    assert result.job.id == job.id
    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.outcome == ExtractionOutcome.SUCCESS


def test_unexpected_worker_exception_leaves_job_processing(setup):
    error = RuntimeError("Unexpected programming error")
    service = setup.service_with(RecordingWorker(error=error))

    with pytest.raises(RuntimeError) as exc_info:
        run(setup, FakeExtractor(page_count=2), service=service)

    assert exc_info.value is error

    job = setup.job_repository.get_job_by_identity(
        setup.content_id, "fake", "1.0", run_config_hash("{}")
    )

    assert job.status == ExtractionJobStatus.PROCESSING
    assert job.total_pages == 2

    pages = get_pages(setup, job.id)
    assert [page.status for page in pages] == [PageExtractionStatus.PENDING] * 2


def test_real_worker_failure_preserves_page_state(setup):
    extractor = FakeExtractor(
        page_count=3,
        outcomes={2: RuntimeError("Unexpected programming error")},
    )

    with pytest.raises(RuntimeError, match="Unexpected programming error"):
        run(setup, extractor)

    job = setup.job_repository.get_job_by_identity(
        setup.content_id, "fake", "1.0", run_config_hash("{}")
    )
    page_1, page_2, page_3 = get_pages(setup, job.id)

    assert job.status == ExtractionJobStatus.PROCESSING
    assert page_1.status == PageExtractionStatus.SUCCEEDED
    assert page_2.status == PageExtractionStatus.PROCESSING
    assert page_3.status == PageExtractionStatus.PENDING


def test_rerun_after_worker_crash_skips_recently_claimed_page(setup):
    with pytest.raises(RuntimeError):
        run(
            setup,
            FakeExtractor(
                page_count=2,
                outcomes={2: RuntimeError("Unexpected programming error")},
            ),
        )

    # Page 2 is still PROCESSING from the crashed run, so the worker skips it
    # until the recovery timeout has elapsed; the job still completes.
    result = run(setup, FakeExtractor(page_count=2))

    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.worker_result.skipped_pages == 2
    assert result.outcome == ExtractionOutcome.PARTIAL_SUCCESS


def test_page_record_mismatch_on_rerun_propagates(setup):
    first = run(setup, FakeExtractor(page_count=2))

    with pytest.raises(ValueError, match="Page records do not match"):
        run(setup, FakeExtractor(page_count=1))

    job = get_job(setup, first.job.id)

    assert job.status == ExtractionJobStatus.PROCESSING


def test_processing_transition_not_persisted_raises(setup, monkeypatch):
    monkeypatch.setattr(
        setup.job_repository,
        "update_job",
        lambda job, connection=None: False,
    )

    extractor = FakeExtractor(page_count=2)

    with pytest.raises(RuntimeError, match="Could not persist extraction job"):
        run(setup, extractor)

    assert extractor.documents[0].closed
    assert count_rows(setup, "page_extractions") == 0


# ---------------------------------------------------------
# Closing the document
# ---------------------------------------------------------

def test_document_is_closed_after_successful_processing(setup):
    extractor = FakeExtractor(page_count=2)

    run(setup, extractor)

    assert len(extractor.documents) == 1
    assert extractor.documents[0].closed


def test_document_is_closed_after_worker_exception(setup):
    extractor = FakeExtractor(page_count=2)
    service = setup.service_with(RecordingWorker(error=RuntimeError("boom")))

    with pytest.raises(RuntimeError, match="boom"):
        run(setup, extractor, service=service)

    assert extractor.documents[0].closed


def test_document_is_closed_after_unexpected_extract_error(setup):
    extractor = FakeExtractor(
        page_count=2,
        outcomes={1: RuntimeError("boom")},
    )

    with pytest.raises(RuntimeError, match="boom"):
        run(setup, extractor)

    assert extractor.documents[0].closed


def test_close_failure_leaves_job_processing_and_propagates(setup):
    error = OSError("Cannot close document")

    with pytest.raises(OSError) as exc_info:
        run(setup, FakeExtractor(page_count=2, close_error=error))

    assert exc_info.value is error

    job = setup.job_repository.get_job_by_identity(
        setup.content_id, "fake", "1.0", run_config_hash("{}")
    )

    assert job.status == ExtractionJobStatus.PROCESSING

    # The pages were fully processed before the close failed.
    assert all(
        page.status == PageExtractionStatus.SUCCEEDED
        for page in get_pages(setup, job.id)
    )


# ---------------------------------------------------------
# Final job update
# ---------------------------------------------------------

def test_final_job_update_exception_propagates(setup, monkeypatch):
    original = setup.job_repository.update_job
    error = sqlite3.OperationalError("database is locked")

    def failing_on_completion(job, connection=None):
        if job.status == ExtractionJobStatus.COMPLETED:
            raise error

        return original(job, connection=connection)

    monkeypatch.setattr(setup.job_repository, "update_job", failing_on_completion)

    extractor = FakeExtractor(page_count=2)

    with pytest.raises(sqlite3.OperationalError) as exc_info:
        run(setup, extractor)

    assert exc_info.value is error
    assert extractor.documents[0].closed

    job = setup.job_repository.get_job_by_identity(
        setup.content_id, "fake", "1.0", run_config_hash("{}")
    )

    assert job.status == ExtractionJobStatus.PROCESSING


def test_final_job_update_not_persisted_raises(setup, monkeypatch):
    original = setup.job_repository.update_job

    def rejecting_completion(job, connection=None):
        if job.status == ExtractionJobStatus.COMPLETED:
            return False

        return original(job, connection=connection)

    monkeypatch.setattr(setup.job_repository, "update_job", rejecting_completion)

    with pytest.raises(RuntimeError, match="Could not persist extraction job"):
        run(setup, FakeExtractor(page_count=2))


# ---------------------------------------------------------
# Input validation
# ---------------------------------------------------------

def test_invalid_content_id_is_rejected_before_any_work(setup):
    extractor = FakeExtractor()

    with pytest.raises(ValueError, match="Invalid content id type"):
        setup.service.run_extraction(
            "not-a-uuid",
            DOCUMENT_PATH,
            extractor,
        )

    assert extractor.opened_paths == []
    assert count_rows(setup, "extraction_jobs") == 0


def test_unknown_content_id_is_rejected_before_opening(setup):
    extractor = FakeExtractor()

    with pytest.raises(sqlite3.IntegrityError):
        setup.service.run_extraction(uuid4(), DOCUMENT_PATH, extractor)

    assert extractor.opened_paths == []
    assert count_rows(setup, "extraction_jobs") == 0


@pytest.mark.parametrize("document_path", [123, None, b"file.pdf"])
def test_invalid_document_path_type_is_rejected(setup, document_path):
    extractor = FakeExtractor()

    with pytest.raises(TypeError, match="document_path"):
        run(setup, extractor, document_path=document_path)

    assert extractor.opened_paths == []
    assert count_rows(setup, "extraction_jobs") == 0


def test_extractor_without_open_document_is_rejected(setup):
    with pytest.raises(TypeError, match="open_document"):
        run(setup, SimpleNamespace(name="fake", version="1.0"))

    assert count_rows(setup, "extraction_jobs") == 0


@pytest.mark.parametrize(
    "config_json",
    ['{"b": 1, "a": 2}', "not json", "[]"],
)
def test_invalid_config_is_rejected_before_any_work(setup, config_json):
    extractor = FakeExtractor()

    with pytest.raises(ValueError):
        run(setup, extractor, config_json=config_json)

    assert extractor.opened_paths == []
    assert count_rows(setup, "extraction_jobs") == 0
