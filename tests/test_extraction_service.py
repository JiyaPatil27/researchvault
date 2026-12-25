from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from uuid import uuid4

import pytest

from researchvault.extraction.exceptions import (
    ExtractionAlreadyRunningError,
    ExtractionFinalizedError,
    ExtractionJobNotFoundError,
    ExtractionNotFinalizableError,
    PermanentExtractionError,
    RetryableExtractionError,
    StaleRunError,
    UnfinishedGenerationError,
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
RUN_TIMEOUT = timedelta(minutes=30)


# ---------------------------------------------------------
# Test doubles
# ---------------------------------------------------------

class FakeOpenedDocument:
    def __init__(self, page_count, outcomes=None, on_extract=None):
        self.page_count = page_count
        self.outcomes = outcomes or {}
        self.on_extract = on_extract
        self.extracted_pages = []
        self.closed = False

    def extract_page(self, page_number):
        self.extracted_pages.append(page_number)

        if self.on_extract is not None:
            self.on_extract(page_number)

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

    on_open / on_extract(page_number) / on_close are hooks that let a test act
    at an exact moment of a run (e.g. let another run take the job over).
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
        on_open=None,
        on_extract=None,
        on_close=None,
    ):
        self.name = name
        self.version = version
        self.page_count = page_count
        self.outcomes = outcomes
        self.open_error = open_error
        self.open_error_at = open_error_at
        self.close_error = close_error
        self.on_open = on_open
        self.on_extract = on_extract
        self.on_close = on_close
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

        document = FakeOpenedDocument(
            self.page_count, self.outcomes, on_extract=self.on_extract
        )
        self.documents.append(document)

        if self.on_open is not None:
            self.on_open()

        try:
            yield document
        finally:
            document.closed = True

            if self.on_close is not None:
                self.on_close()

            if self.close_error is not None:
                raise self.close_error


class RecordingWorker:
    """Stands in for the worker; never touches page records itself."""

    def __init__(self, result=None, error=None):
        self.result = result or WorkerResult(0, 0, 0, 0, 0)
        self.error = error
        self.calls = []

    def process_pages(self, job_id, document, run_token):
        self.calls.append((job_id, document, run_token))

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
        service=ExtractionService(
            job_repository, page_repository, worker, RUN_TIMEOUT
        ),
        service_with=lambda w: ExtractionService(
            job_repository, page_repository, w, RUN_TIMEOUT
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


def current_job(setup, generation=1, version="1.0", config_json="{}"):
    return setup.job_repository.get_job_by_identity(
        setup.content_id, "fake", version, run_config_hash(config_json), generation
    )


def expire_claim(setup, job_id):
    """Make the job's run claim look abandoned (older than the run timeout)."""
    with sqlite3.connect(setup.db_path) as conn:
        conn.execute(
            "UPDATE extraction_jobs SET run_claimed_at = '2000-01-01T00:00:00+00:00' "
            "WHERE id = ? AND run_token IS NOT NULL",
            (str(job_id),),
        )


def expire_processing_pages(setup, job_id):
    """Make pages left PROCESSING look abandoned (older than the page timeout)."""
    with sqlite3.connect(setup.db_path) as conn:
        conn.execute(
            "UPDATE page_extractions "
            "SET processing_started_at = '2000-01-01T00:00:00+00:00' "
            "WHERE job_id = ? AND status = 'processing'",
            (str(job_id),),
        )


def take_over(setup, job):
    """Let another run take over `job`; returns the job as the new owner holds it."""
    expire_claim(setup, job.id)
    return setup.job_repository.claim_run(job.id, RUN_TIMEOUT)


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
    existing = setup.job_repository.create_next_generation(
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
    job = setup.job_repository.create_next_generation(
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
    job = setup.job_repository.create_next_generation(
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
        def process_pages(self, job_id, document, run_token):
            page = setup.page_repository.get_page_by_number(job_id, 1)
            claimed = setup.page_repository.claim_page_for_processing(
                page.id, timedelta(minutes=5), run_token
            )
            setup.page_repository.save_page_result(
                replace(
                    claimed,
                    status=PageExtractionStatus.SUCCEEDED,
                    text="Real text",
                    method="fake_extractor",
                    processing_started_at=None,
                ),
                run_token,
            )

            return super().process_pages(job_id, document, run_token)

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

    job = current_job(setup)

    # A failed attempt: retryable in the same generation, claim released.
    assert job.status == ExtractionJobStatus.FAILED
    assert job.generation == 1
    assert not job.is_finalized
    assert job.run_token is None
    assert get_pages(setup, job.id) == []


def test_failed_job_can_be_retried_successfully(setup):
    with pytest.raises(OSError):
        run(setup, FakeExtractor(open_error=OSError("Cannot open document")))

    result = run(setup, FakeExtractor(page_count=2))

    # The retry resumed the same generation rather than starting a new one.
    assert result.job.generation == 1
    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.job.is_finalized
    assert result.outcome == ExtractionOutcome.SUCCESS
    assert count_rows(setup, "extraction_jobs") == 1


def test_failure_persisting_failed_status_propagates_with_original_as_context(
    setup,
    monkeypatch,
):
    open_error = OSError("Cannot open document")
    persistence_error = sqlite3.OperationalError("database is locked")

    def failing_fail_run(job_id, run_token, connection=None):
        raise persistence_error

    monkeypatch.setattr(setup.job_repository, "fail_run", failing_fail_run)

    with pytest.raises(sqlite3.OperationalError) as exc_info:
        run(setup, FakeExtractor(open_error=open_error))

    assert exc_info.value is persistence_error
    assert exc_info.value.__context__ is open_error


def test_run_that_lost_its_claim_cannot_record_the_open_failure(setup):
    error = OSError("Cannot open document")
    extractor = FakeExtractor(open_error=error)

    # The job is taken over while this run is still trying to open the document.
    original_open = extractor.open_document

    def open_after_takeover(path):
        take_over(setup, current_job(setup))
        return original_open(path)

    extractor.open_document = open_after_takeover

    with pytest.raises(StaleRunError) as exc_info:
        run(setup, extractor)

    assert exc_info.value.__context__ is error

    # The new owner's state was not overwritten with FAILED.
    job = current_job(setup)
    assert job.status == ExtractionJobStatus.PROCESSING
    assert job.run_token is not None


# ---------------------------------------------------------
# Failures after the document is open
# ---------------------------------------------------------

def test_page_initialization_failure_does_not_complete_job(setup, monkeypatch):
    error = sqlite3.OperationalError("disk I/O error")

    def failing_initialize_pages(job_id, run_token, page_count, connection=None):
        raise error

    monkeypatch.setattr(
        setup.page_repository, "initialize_pages", failing_initialize_pages
    )

    worker = RecordingWorker()
    service = setup.service_with(worker)
    extractor = FakeExtractor(page_count=5)

    with pytest.raises(sqlite3.OperationalError) as exc_info:
        run(setup, extractor, service=service)

    assert exc_info.value is error
    assert worker.calls == []
    assert extractor.documents[0].closed

    job = current_job(setup)

    assert job.status == ExtractionJobStatus.PROCESSING
    assert job.total_pages == 5
    assert not job.is_finalized
    assert get_pages(setup, job.id) == []

    # Recoverable: once the abandoned claim expires, a retry completes normally.
    monkeypatch.undo()
    expire_claim(setup, job.id)
    result = run(setup, FakeExtractor(page_count=5))

    assert result.job.id == job.id
    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.job.is_finalized
    assert result.outcome == ExtractionOutcome.SUCCESS


def test_unexpected_worker_exception_leaves_job_processing(setup):
    error = RuntimeError("Unexpected programming error")
    service = setup.service_with(RecordingWorker(error=error))

    with pytest.raises(RuntimeError) as exc_info:
        run(setup, FakeExtractor(page_count=2), service=service)

    assert exc_info.value is error

    job = current_job(setup)

    # Neither failed nor completed nor frozen: it stays owned until the claim
    # expires, and is then recoverable.
    assert job.status == ExtractionJobStatus.PROCESSING
    assert job.total_pages == 2
    assert not job.is_finalized
    assert job.run_token is not None

    pages = get_pages(setup, job.id)
    assert [page.status for page in pages] == [PageExtractionStatus.PENDING] * 2


def test_real_worker_failure_preserves_page_state(setup):
    extractor = FakeExtractor(
        page_count=3,
        outcomes={2: RuntimeError("Unexpected programming error")},
    )

    with pytest.raises(RuntimeError, match="Unexpected programming error"):
        run(setup, extractor)

    job = current_job(setup)
    page_1, page_2, page_3 = get_pages(setup, job.id)

    assert job.status == ExtractionJobStatus.PROCESSING
    assert not job.is_finalized
    assert page_1.status == PageExtractionStatus.SUCCEEDED
    assert page_2.status == PageExtractionStatus.PROCESSING
    assert page_3.status == PageExtractionStatus.PENDING


def test_rerun_while_a_crashed_run_still_holds_the_claim_is_rejected(setup):
    with pytest.raises(RuntimeError):
        run(
            setup,
            FakeExtractor(
                page_count=2,
                outcomes={2: RuntimeError("Unexpected programming error")},
            ),
        )

    extractor = FakeExtractor(page_count=2)

    with pytest.raises(ExtractionAlreadyRunningError):
        run(setup, extractor)

    assert extractor.opened_paths == []


def test_rerun_after_worker_crash_skips_recently_claimed_page(setup):
    with pytest.raises(RuntimeError):
        run(
            setup,
            FakeExtractor(
                page_count=2,
                outcomes={2: RuntimeError("Unexpected programming error")},
            ),
        )

    expire_claim(setup, current_job(setup).id)

    # The job claim expired, but page 2 was claimed only moments ago, so the
    # worker still skips it until the page recovery timeout has elapsed.
    result = run(setup, FakeExtractor(page_count=2))

    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.job.generation == 1
    assert result.worker_result.skipped_pages == 2
    assert result.outcome == ExtractionOutcome.PARTIAL_SUCCESS

    # A page that is still PROCESSING prevents finalization: the generation
    # stays open so a later run can finish it.
    assert not result.job.is_finalized


def test_crashed_run_is_fully_recovered_once_both_timeouts_elapse(setup):
    with pytest.raises(RuntimeError):
        run(
            setup,
            FakeExtractor(
                page_count=2,
                outcomes={2: RuntimeError("Unexpected programming error")},
            ),
        )

    job = current_job(setup)
    expire_claim(setup, job.id)
    expire_processing_pages(setup, job.id)

    result = run(setup, FakeExtractor(page_count=2))

    assert result.job.id == job.id
    assert result.worker_result.processed_pages == 1
    assert result.outcome == ExtractionOutcome.SUCCESS
    assert result.job.is_finalized


def test_page_record_mismatch_on_rerun_propagates(setup):
    retryable = RetryableExtractionError("Temporary glitch")
    first = run(
        setup,
        FakeExtractor(page_count=2, outcomes={2: retryable}),
    )
    assert not first.job.is_finalized

    with pytest.raises(ValueError, match="Page records do not match"):
        run(setup, FakeExtractor(page_count=1))

    job = get_job(setup, first.job.id)

    # Unexpected: the generation is left owned by the failed run, not frozen.
    assert job.status == ExtractionJobStatus.PROCESSING
    assert not job.is_finalized


def test_run_that_loses_its_claim_while_opening_cannot_record_the_page_count(setup):
    extractor = FakeExtractor(
        page_count=2,
        on_open=lambda: take_over(setup, current_job(setup)),
    )

    with pytest.raises(StaleRunError):
        run(setup, extractor)

    assert extractor.documents[0].closed
    assert count_rows(setup, "page_extractions") == 0

    # The new owner's job state is untouched by the stale run.
    job = current_job(setup)
    assert job.total_pages is None
    assert job.status == ExtractionJobStatus.PROCESSING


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

    job = current_job(setup)

    # A close failure must never produce a finalized (frozen) generation.
    assert job.status == ExtractionJobStatus.PROCESSING
    assert not job.is_finalized
    assert job.finalized_at is None

    # The pages were fully processed before the close failed.
    assert all(
        page.status == PageExtractionStatus.SUCCEEDED
        for page in get_pages(setup, job.id)
    )


def test_close_failure_generation_is_recoverable_and_then_finalizes(setup):
    with pytest.raises(OSError):
        run(setup, FakeExtractor(page_count=2, close_error=OSError("boom")))

    expire_claim(setup, current_job(setup).id)

    result = run(setup, FakeExtractor(page_count=2))

    assert result.job.generation == 1
    assert result.job.is_finalized
    assert result.worker_result.skipped_pages == 2


# ---------------------------------------------------------
# Final job update
# ---------------------------------------------------------

def test_final_job_update_exception_propagates(setup, monkeypatch):
    error = sqlite3.OperationalError("database is locked")

    def failing_finalize_run(job_id, run_token, connection=None):
        raise error

    monkeypatch.setattr(setup.job_repository, "finalize_run", failing_finalize_run)

    extractor = FakeExtractor(page_count=2)

    with pytest.raises(sqlite3.OperationalError) as exc_info:
        run(setup, extractor)

    assert exc_info.value is error
    assert extractor.documents[0].closed

    job = current_job(setup)

    assert job.status == ExtractionJobStatus.PROCESSING
    assert not job.is_finalized


def test_failure_to_complete_an_unfinalizable_pass_propagates(setup, monkeypatch):
    error = sqlite3.OperationalError("database is locked")

    def failing_complete_run(job_id, run_token, connection=None):
        raise error

    monkeypatch.setattr(setup.job_repository, "complete_run", failing_complete_run)

    # A retryable failure means finalization is refused, so the pass is
    # completed instead; failing to record that must not be swallowed.
    extractor = FakeExtractor(
        page_count=2,
        outcomes={2: RetryableExtractionError("Temporary glitch")},
    )

    with pytest.raises(sqlite3.OperationalError) as exc_info:
        run(setup, extractor)

    assert exc_info.value is error
    assert not current_job(setup).is_finalized


def test_run_that_loses_its_claim_before_finalizing_does_not_overwrite_the_new_owner(
    setup,
):
    extractor = FakeExtractor(
        page_count=2,
        on_close=lambda: take_over(setup, current_job(setup)),
    )

    with pytest.raises(StaleRunError):
        run(setup, extractor)

    job = current_job(setup)

    assert not job.is_finalized
    assert job.status == ExtractionJobStatus.PROCESSING
    assert job.run_token is not None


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


# ---------------------------------------------------------
# Generations: resume, reuse, explicit new generation
# ---------------------------------------------------------

def test_first_extraction_is_generation_one_and_is_finalized(setup):
    result = run(setup, FakeExtractor(page_count=3))

    assert result.job.generation == 1
    assert result.job.is_finalized
    assert result.job.finalization_reason is None
    assert result.job.run_token is None
    assert result.outcome == ExtractionOutcome.SUCCESS


def test_retry_resumes_the_existing_generation(setup):
    first = run(
        setup,
        FakeExtractor(
            page_count=3,
            outcomes={2: RetryableExtractionError("Temporary glitch")},
        ),
    )

    # A pass that leaves a retryable failure must not finalize the generation.
    assert first.job.status == ExtractionJobStatus.COMPLETED
    assert not first.job.is_finalized
    assert first.job.run_token is None
    assert first.outcome == ExtractionOutcome.PARTIAL_SUCCESS

    second = run(setup, FakeExtractor(page_count=3))

    assert second.job.id == first.job.id
    assert second.job.generation == 1
    assert second.job.is_finalized
    assert second.outcome == ExtractionOutcome.SUCCESS
    assert count_rows(setup, "extraction_jobs") == 1


def test_default_run_returns_the_finalized_result_without_reprocessing(setup):
    first = run(setup, FakeExtractor(page_count=3))

    extractor = FakeExtractor(page_count=3)
    second = run(setup, extractor)

    assert second.job == first.job
    assert second.outcome == first.outcome
    assert second.worker_result is None

    # Neither opened nor reprocessed.
    assert extractor.opened_paths == []
    assert extractor.documents == []
    assert count_rows(setup, "extraction_jobs") == 1


def test_finalized_result_is_reused_even_if_the_new_extractor_would_differ(setup):
    run(setup, FakeExtractor(page_count=3))

    # Same identity, but this time the document would extract differently.
    extractor = FakeExtractor(
        page_count=3,
        outcomes={1: PermanentExtractionError("Corrupt page")},
    )
    result = run(setup, extractor)

    assert result.outcome == ExtractionOutcome.SUCCESS
    assert extractor.opened_paths == []


def test_new_generation_is_created_only_when_explicitly_requested(setup):
    first = run(setup, FakeExtractor(page_count=3))

    implicit = run(setup, FakeExtractor(page_count=3))
    assert implicit.job.id == first.job.id

    extractor = FakeExtractor(page_count=2)
    explicit = run(setup, extractor, new_generation=True)

    assert explicit.job.generation == 2
    assert explicit.job.id != first.job.id
    assert explicit.job.total_pages == 2
    assert explicit.job.is_finalized
    assert explicit.worker_result.processed_pages == 2
    assert len(extractor.documents) == 1

    # The earlier generation is untouched.
    assert get_job(setup, first.job.id) == first.job
    assert len(get_pages(setup, first.job.id)) == 3
    assert len(get_pages(setup, explicit.job.id)) == 2


def test_default_run_after_a_new_generation_returns_the_latest_finalized_result(
    setup,
):
    run(setup, FakeExtractor(page_count=3))
    second = run(setup, FakeExtractor(page_count=2), new_generation=True)

    extractor = FakeExtractor(page_count=9)
    result = run(setup, extractor)

    assert result.job.id == second.job.id
    assert result.job.generation == 2
    assert extractor.opened_paths == []


def test_generations_keep_incrementing(setup):
    generations = [
        run(setup, FakeExtractor(page_count=1), new_generation=True).job.generation
        for _ in range(3)
    ]

    assert generations == [1, 2, 3]


def test_new_generation_cannot_bypass_an_unfinished_generation(setup):
    first = run(
        setup,
        FakeExtractor(
            page_count=2,
            outcomes={2: RetryableExtractionError("Temporary glitch")},
        ),
    )
    assert not first.job.is_finalized

    extractor = FakeExtractor(page_count=2)

    with pytest.raises(UnfinishedGenerationError):
        run(setup, extractor, new_generation=True)

    assert extractor.opened_paths == []
    assert count_rows(setup, "extraction_jobs") == 1
    assert get_job(setup, first.job.id) == first.job


def test_new_generation_cannot_bypass_a_failed_unfinished_generation(setup):
    with pytest.raises(OSError):
        run(setup, FakeExtractor(open_error=OSError("Cannot open document")))

    with pytest.raises(UnfinishedGenerationError):
        run(setup, FakeExtractor(), new_generation=True)

    assert count_rows(setup, "extraction_jobs") == 1


def test_new_generation_on_a_fresh_identity_is_generation_one(setup):
    result = run(setup, FakeExtractor(page_count=1), new_generation=True)

    assert result.job.generation == 1


def test_new_generation_is_keyword_only(setup):
    with pytest.raises(TypeError):
        setup.service.run_extraction(
            setup.content_id, DOCUMENT_PATH, FakeExtractor(), "{}", True
        )


def test_different_extractor_version_or_config_start_at_generation_one(setup):
    base = run(setup, FakeExtractor(page_count=1))
    run(setup, FakeExtractor(page_count=1), new_generation=True)
    other_version = run(setup, FakeExtractor(page_count=1, version="2.0"))
    other_config = run(setup, FakeExtractor(page_count=1), config_json='{"dpi":300}')

    assert base.job.generation == 1
    assert other_version.job.generation == 1
    assert other_config.job.generation == 1
    assert count_rows(setup, "extraction_jobs") == 4


def test_unfinished_generation_of_another_identity_does_not_block(setup):
    run(
        setup,
        FakeExtractor(
            page_count=1, outcomes={1: RetryableExtractionError("Temporary glitch")}
        ),
    )

    result = run(setup, FakeExtractor(page_count=1, version="2.0"), new_generation=True)

    assert result.job.generation == 1
    assert result.job.is_finalized


# ---------------------------------------------------------
# Finalization after a processing pass
# ---------------------------------------------------------

def test_permanent_failures_and_blank_pages_are_terminal_and_finalize(setup):
    result = run(
        setup,
        FakeExtractor(
            page_count=3,
            outcomes={2: PermanentExtractionError("Corrupt page")},
        ),
    )

    assert result.job.is_finalized
    assert result.outcome == ExtractionOutcome.PARTIAL_SUCCESS


def test_every_page_failing_permanently_still_finalizes(setup):
    error = PermanentExtractionError("Corrupt page")

    result = run(
        setup,
        FakeExtractor(page_count=2, outcomes={1: error, 2: error}),
    )

    assert result.job.is_finalized
    assert result.outcome == ExtractionOutcome.NO_USABLE_TEXT


def test_empty_document_is_finalized(setup):
    result = run(setup, FakeExtractor(page_count=0))

    assert result.job.is_finalized
    assert result.outcome == ExtractionOutcome.NO_USABLE_TEXT


def test_retryable_failure_keeps_the_generation_open_and_the_error_details(setup):
    result = run(
        setup,
        FakeExtractor(
            page_count=2,
            outcomes={2: RetryableExtractionError("Temporary glitch")},
        ),
    )

    page = get_pages(setup, result.job.id)[1]

    assert not result.job.is_finalized
    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert page.status == PageExtractionStatus.RETRYABLE_FAILURE
    assert page.error_type == "RetryableExtractionError"
    assert page.error_message == "Temporary glitch"
    assert result.worker_result.retryable_failures == 1


def test_finalization_happens_only_after_the_document_has_closed(setup):
    observed = []

    def on_close():
        job = current_job(setup)
        observed.append((job.is_finalized, job.run_token is not None))

    result = run(setup, FakeExtractor(page_count=2, on_close=on_close))

    # While the document was being closed the job was still open and owned.
    assert observed == [(False, True)]
    assert result.job.is_finalized
    assert result.job.run_token is None


def test_unexpected_exception_never_finalizes(setup):
    service = setup.service_with(RecordingWorker(error=RuntimeError("boom")))

    with pytest.raises(RuntimeError):
        run(setup, FakeExtractor(page_count=2), service=service)

    assert not current_job(setup).is_finalized


def test_finalized_generation_rejects_further_modification_through_the_database(
    setup,
):
    result = run(setup, FakeExtractor(page_count=2))

    with sqlite3.connect(setup.db_path) as conn:
        with pytest.raises(sqlite3.IntegrityError, match="finalized"):
            conn.execute(
                "UPDATE page_extractions SET text = 'tampered' WHERE job_id = ?",
                (str(result.job.id),),
            )

        with pytest.raises(sqlite3.IntegrityError, match="finalized"):
            conn.execute(
                "UPDATE extraction_jobs SET total_pages = 9 WHERE id = ?",
                (str(result.job.id),),
            )


# ---------------------------------------------------------
# Explicit finalization (abandoning retryable failures)
# ---------------------------------------------------------

def finalize(setup, extractor=None, reason="Not worth retrying", **kwargs):
    return setup.service.finalize_extraction(
        setup.content_id,
        extractor or FakeExtractor(),
        kwargs.pop("config_json", "{}"),
        reason=reason,
    )


def run_with_retryable_failure(setup):
    return run(
        setup,
        FakeExtractor(
            page_count=3,
            outcomes={2: RetryableExtractionError("Temporary glitch")},
        ),
    )


def test_explicit_finalization_freezes_retryable_failures_with_a_reason(setup):
    opened = run_with_retryable_failure(setup)
    pages_before = get_pages(setup, opened.job.id)

    result = finalize(setup, reason="  Source is flaky; not worth retrying  ")

    assert result.job.id == opened.job.id
    assert result.job.is_finalized
    assert result.job.finalization_reason == "Source is flaky; not worth retrying"
    assert result.job.status == ExtractionJobStatus.COMPLETED
    assert result.outcome == ExtractionOutcome.PARTIAL_SUCCESS
    assert result.worker_result is None

    # Statuses and error details are exactly as the failed pass left them.
    pages_after = get_pages(setup, opened.job.id)
    assert pages_after == pages_before
    assert pages_after[1].status == PageExtractionStatus.RETRYABLE_FAILURE
    assert pages_after[1].error_message == "Temporary glitch"


def test_a_manually_finalized_result_is_reused_not_retried(setup):
    run_with_retryable_failure(setup)
    finalize(setup)

    extractor = FakeExtractor(page_count=3)
    result = run(setup, extractor)

    assert result.job.is_finalized
    assert result.worker_result is None
    assert extractor.opened_paths == []
    assert (
        get_pages(setup, result.job.id)[1].status
        == PageExtractionStatus.RETRYABLE_FAILURE
    )


def test_a_manually_finalized_result_can_be_superseded_by_a_new_generation(setup):
    first = run_with_retryable_failure(setup)
    finalize(setup)

    second = run(setup, FakeExtractor(page_count=3), new_generation=True)

    assert second.job.generation == 2
    assert second.outcome == ExtractionOutcome.SUCCESS
    # The frozen partial result is still there, unchanged.
    assert (
        get_pages(setup, first.job.id)[1].status
        == PageExtractionStatus.RETRYABLE_FAILURE
    )


@pytest.mark.parametrize("reason", ["", "   ", None, 5])
def test_explicit_finalization_requires_a_reason(setup, reason):
    run_with_retryable_failure(setup)

    with pytest.raises(ValueError, match="reason"):
        finalize(setup, reason=reason)

    assert not current_job(setup).is_finalized


def test_finalize_extraction_requires_the_reason_as_a_keyword(setup):
    with pytest.raises(TypeError):
        setup.service.finalize_extraction(
            setup.content_id, FakeExtractor(), "{}", "a reason"
        )


def test_finalizing_nothing_is_rejected(setup):
    with pytest.raises(ExtractionJobNotFoundError):
        finalize(setup)


def test_finalizing_an_already_finalized_extraction_is_rejected(setup):
    run(setup, FakeExtractor(page_count=1))

    with pytest.raises(ExtractionJobNotFoundError):
        finalize(setup)


def test_open_failure_can_be_finalized_as_a_failed_result(setup):
    with pytest.raises(OSError):
        run(setup, FakeExtractor(open_error=OSError("Cannot open document")))

    result = finalize(setup, reason="Document is corrupt")

    assert result.job.is_finalized
    assert result.job.status == ExtractionJobStatus.FAILED
    assert result.job.finalization_reason == "Document is corrupt"
    assert result.outcome == ExtractionOutcome.FAILED
    assert get_pages(setup, result.job.id) == []

    # Later default runs return the frozen failure instead of retrying.
    extractor = FakeExtractor(page_count=2)
    again = run(setup, extractor)

    assert again.outcome == ExtractionOutcome.FAILED
    assert extractor.opened_paths == []


def test_failed_open_attempts_stay_retryable_until_explicitly_finalized(setup):
    for _ in range(3):
        with pytest.raises(OSError):
            run(setup, FakeExtractor(open_error=OSError("Cannot open document")))

        job = current_job(setup)
        assert job.status == ExtractionJobStatus.FAILED
        assert not job.is_finalized
        assert job.generation == 1

    assert run(setup, FakeExtractor(page_count=1)).job.is_finalized


def test_cannot_finalize_while_a_run_is_active(setup):
    started = run_with_retryable_failure(setup)
    setup.job_repository.claim_run(started.job.id, RUN_TIMEOUT)

    with pytest.raises(ExtractionAlreadyRunningError):
        finalize(setup)

    assert not current_job(setup).is_finalized


def test_cannot_finalize_over_a_page_that_is_still_processing(setup):
    with pytest.raises(RuntimeError):
        run(
            setup,
            FakeExtractor(
                page_count=2,
                outcomes={2: RuntimeError("Unexpected programming error")},
            ),
        )

    job = current_job(setup)
    expire_claim(setup, job.id)

    with pytest.raises(ExtractionNotFinalizableError, match="processing"):
        finalize(setup)

    persisted = current_job(setup)
    assert not persisted.is_finalized
    assert get_pages(setup, job.id)[1].status == PageExtractionStatus.PROCESSING


def test_cannot_finalize_over_a_pending_page(setup):
    service = setup.service_with(RecordingWorker())
    run(setup, FakeExtractor(page_count=2), service=service)  # pages stay pending

    with pytest.raises(ExtractionNotFinalizableError, match="pending"):
        finalize(setup)


# ---------------------------------------------------------
# Run ownership and recovery
# ---------------------------------------------------------

def test_a_second_run_is_rejected_while_the_first_is_active(setup):
    started = setup.job_repository.create_next_generation(
        ExtractionJobTemplate(setup)
    )
    setup.job_repository.claim_run(started.id, RUN_TIMEOUT)

    extractor = FakeExtractor()

    with pytest.raises(ExtractionAlreadyRunningError):
        run(setup, extractor)

    assert extractor.opened_paths == []
    assert current_job(setup).run_token is not None


def ExtractionJobTemplate(setup, **overrides):
    from researchvault.models.extraction_job import ExtractionJob

    values = {
        "content_id": setup.content_id,
        "extractor_name": "fake",
        "extractor_version": "1.0",
    }
    values.update(overrides)
    return ExtractionJob(**values)


def test_an_abandoned_run_is_recovered_after_the_timeout(setup):
    started = setup.job_repository.create_next_generation(ExtractionJobTemplate(setup))
    setup.job_repository.claim_run(started.id, RUN_TIMEOUT)
    expire_claim(setup, started.id)

    result = run(setup, FakeExtractor(page_count=2))

    assert result.job.id == started.id
    assert result.job.is_finalized
    assert result.outcome == ExtractionOutcome.SUCCESS


def test_claim_is_released_after_a_normal_pass(setup):
    result = run(
        setup,
        FakeExtractor(
            page_count=2,
            outcomes={2: RetryableExtractionError("Temporary glitch")},
        ),
    )

    assert result.job.run_token is None
    assert result.job.run_claimed_at is None
    assert current_job(setup).run_token is None

    # So the next run can start immediately, without waiting for any timeout.
    assert run(setup, FakeExtractor(page_count=2)).job.is_finalized


def test_stale_run_cannot_overwrite_a_recovered_run(setup):
    """
    Run A stalls while extracting page 1. Its claim expires and run B takes the
    job over and finishes what it can. When A wakes up, nothing it writes may
    land.
    """
    state = {}

    def run_b_while_a_is_stalled(page_number):
        if page_number != 1 or "b_result" in state:
            return

        expire_claim(setup, current_job(setup).id)
        state["b_result"] = run(setup, FakeExtractor(page_count=3))

    extractor_a = FakeExtractor(page_count=3, on_extract=run_b_while_a_is_stalled)

    with pytest.raises(StaleRunError):
        run(setup, extractor_a)

    b_result = state["b_result"]
    job = current_job(setup)
    pages = get_pages(setup, job.id)

    # Run A's stalled page 1 was never written by A (B skipped it as recently
    # claimed), while B's own results are intact.
    assert extractor_a.documents[0].extracted_pages == [1]
    assert pages[0].status == PageExtractionStatus.PROCESSING
    assert pages[0].text is None
    assert [page.status for page in pages[1:]] == [PageExtractionStatus.SUCCEEDED] * 2
    assert pages[1].text == "Text of page 2"

    # B's view of the job is what is stored; A did not change it.
    assert job.id == b_result.job.id
    assert job.status == b_result.job.status
    assert job.updated_at == b_result.job.updated_at
    assert job.run_token is None


def test_stale_run_cannot_finalize_after_takeover(setup):
    state = {}

    def takeover_then_complete(page_number):
        if page_number == 1 and "b" not in state:
            expire_claim(setup, current_job(setup).id)
            expire_processing_pages(setup, current_job(setup).id)
            state["b"] = run(setup, FakeExtractor(page_count=2))

    # B finished and froze the generation, so A is told the job is finalized
    # (it is also no longer the owner); either way its write is refused.
    with pytest.raises(ExtractionFinalizedError):
        run(setup, FakeExtractor(page_count=2, on_extract=takeover_then_complete))

    # B ran to completion and froze the result; A could not touch it.
    assert state["b"].job.is_finalized
    assert current_job(setup) == state["b"].job


def test_active_run_is_not_disturbed_by_a_competing_attempt(setup):
    observed = {}

    def competing_attempt(page_number):
        if page_number != 1:
            return
        competitor = FakeExtractor(page_count=2)
        try:
            run(setup, competitor)
        except ExtractionAlreadyRunningError as exc:
            observed["error"] = exc
        observed["opened"] = competitor.opened_paths

    result = run(setup, FakeExtractor(page_count=2, on_extract=competing_attempt))

    assert isinstance(observed["error"], ExtractionAlreadyRunningError)
    assert observed["opened"] == []
    assert result.job.is_finalized
    assert result.outcome == ExtractionOutcome.SUCCESS


def test_run_timeout_is_validated(setup):
    with pytest.raises(TypeError, match="run_timeout"):
        ExtractionService(setup.job_repository, setup.page_repository, setup.worker, 30)

    for bad in (timedelta(0), timedelta(minutes=-1)):
        with pytest.raises(ValueError, match="run_timeout"):
            ExtractionService(
                setup.job_repository, setup.page_repository, setup.worker, bad
            )


# ---------------------------------------------------------
# Concurrency through the whole service (real threads)
# ---------------------------------------------------------

def test_concurrent_runs_process_the_document_exactly_once(
    extraction_db_path, extraction_content_id
):
    import threading
    import time

    threads = 6
    barrier = threading.Barrier(threads)
    opens = []
    outcomes = [None] * threads

    class SlowExtractor(FakeExtractor):
        def open_document(self, path):
            opens.append(threading.get_ident())
            return super().open_document(path)

    def slow_page(page_number):
        time.sleep(0.05)

    def attempt(index):
        job_repository = ExtractionJobRepository(extraction_db_path)
        page_repository = PageExtractionRepository(extraction_db_path)
        service = ExtractionService(
            job_repository,
            page_repository,
            ExtractionWorker(page_repository, timedelta(minutes=5)),
            RUN_TIMEOUT,
        )
        extractor = SlowExtractor(page_count=3, on_extract=slow_page)

        barrier.wait()
        try:
            outcomes[index] = ("ok", service.run_extraction(
                extraction_content_id, DOCUMENT_PATH, extractor
            ))
        except Exception as exc:  # noqa: BLE001 - recorded for assertions
            outcomes[index] = ("error", exc)

    pool = [threading.Thread(target=attempt, args=(i,)) for i in range(threads)]
    for thread in pool:
        thread.start()
    for thread in pool:
        thread.join(timeout=30)

    assert all(outcome is not None for outcome in outcomes), "a thread hung"

    successes = [value for kind, value in outcomes if kind == "ok"]
    errors = [value for kind, value in outcomes if kind == "error"]

    # One run did the work; every other caller either found it running or
    # arrived after it finished and was handed the frozen result.
    assert len(opens) == 1
    assert all(isinstance(error, ExtractionAlreadyRunningError) for error in errors)
    assert len(successes) + len(errors) == threads
    assert sum(1 for result in successes if result.worker_result is not None) == 1
    assert {result.job.generation for result in successes} == {1}
    assert all(result.job.is_finalized for result in successes)

    conn = sqlite3.connect(extraction_db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM extraction_jobs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM page_extractions").fetchone()[0] == 3
    finally:
        conn.close()
