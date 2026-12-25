
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from researchvault.extraction.exceptions import (
    PermanentExtractionError,
    RetryableExtractionError,
)
from researchvault.extraction.extractors.base import ExtractedPageContent
from researchvault.extraction.worker import (
    ExtractionWorker,
    WorkerResult,
)
from researchvault.models.extraction_enums import PageExtractionStatus
from researchvault.repositories.extraction_job_repository import (
    ExtractionJobRepository,
)
from researchvault.repositories.page_extraction_repository import (
    PageExtractionRepository,
)


class FakeOpenedDocument:
    """A controllable document for testing worker behavior."""

    def __init__(self, page_count, outcomes=None):
        self.page_count = page_count
        self.outcomes = outcomes or {}
        self.extracted_pages = []

    def extract_page(self, page_number):
        self.extracted_pages.append(page_number)

        outcome = self.outcomes.get(page_number)

        if isinstance(outcome, Exception):
            raise outcome

        if outcome is not None:
            return outcome

        return ExtractedPageContent(
            text=f"Extracted text from page {page_number}",
            method="fake_extractor",
        )


@pytest.fixture
def worker_setup(
    extraction_db_path,
    make_extraction_job,
    make_page_extraction,
):
    job_repository = ExtractionJobRepository(extraction_db_path)
    page_repository = PageExtractionRepository(extraction_db_path)
  
    worker = ExtractionWorker(
        page_repository=page_repository,
        recovery_timeout=timedelta(minutes=5),
    )

    def create_job_with_pages(page_count, page_overrides=None):
        """Create a job owned by a run, with its page records.

        Returns the claimed job; `job.run_token` is the run's fencing token.
        """
        job = job_repository.create_next_generation(make_extraction_job())
        job = job_repository.claim_run(job.id, timedelta(minutes=30))
        job = job_repository.set_total_pages(job.id, job.run_token, page_count)

        pages = []

        for page_number in range(1, page_count + 1):
            overrides = (page_overrides or {}).get(page_number, {})

            page = page_repository.create_or_get(
                make_page_extraction(
                    job_id=job.id,
                    page_number=page_number,
                    **overrides,
                )
            )

            pages.append(page)

        return job, pages

    return worker, page_repository, create_job_with_pages


# ---------------------------------------------------------
# Successful extraction
# ---------------------------------------------------------

def test_processes_all_pages_successfully(worker_setup):
    worker, repository, create_job = worker_setup

    job, pages = create_job(page_count=5)
    document = FakeOpenedDocument(page_count=5)

    result = worker.process_pages(job.id, document, job.run_token)

    assert result == WorkerResult(
        processed_pages=5,
        succeeded_pages=5,
        retryable_failures=0,
        permanent_failures=0,
        skipped_pages=0,
    )

    assert document.extracted_pages == [1, 2, 3, 4, 5]

    for page_number in range(1, 6):
        page = repository.get_page_by_number(job.id, page_number)

        assert page.status == PageExtractionStatus.SUCCEEDED
        assert page.text == f"Extracted text from page {page_number}"
        assert page.method == "fake_extractor"
        assert page.attempt_count == 1
        assert page.processing_started_at is None
        assert page.error_type is None
        assert page.error_message is None


def test_successful_extraction_preserves_empty_text(worker_setup):
    worker, repository, create_job = worker_setup

    job, _ = create_job(page_count=1)

    document = FakeOpenedDocument(
        page_count=1,
        outcomes={
            1: ExtractedPageContent(
                text="",
                method="fake_extractor",
            )
        },
    )

    result = worker.process_pages(job.id, document, job.run_token)

    page = repository.get_page_by_number(job.id, 1)

    assert result.succeeded_pages == 1
    assert page.status == PageExtractionStatus.SUCCEEDED
    assert page.text == ""


# ---------------------------------------------------------
# Page-level failures
# ---------------------------------------------------------

def test_retryable_failure_does_not_stop_later_pages(worker_setup):
    worker, repository, create_job = worker_setup

    job, _ = create_job(page_count=3)  # DB now has 1 job + 3 PENDING pages

    document = FakeOpenedDocument(
        page_count=3,
        outcomes={
            1: RetryableExtractionError("Temporary resource error"),
        },
    )

    result = worker.process_pages(job.id, document, job.run_token)

    assert result == WorkerResult(
        processed_pages=3,
        succeeded_pages=2,
        retryable_failures=1,
        permanent_failures=0,
        skipped_pages=0,
    )

    assert document.extracted_pages == [1, 2, 3]

    page_1 = repository.get_page_by_number(job.id, 1)
    page_2 = repository.get_page_by_number(job.id, 2)
    page_3 = repository.get_page_by_number(job.id, 3)

    assert page_1.status == PageExtractionStatus.RETRYABLE_FAILURE
    assert page_1.error_type == "RetryableExtractionError"
    assert page_1.error_message == "Temporary resource error"
    assert page_1.processing_started_at is None

    assert page_2.status == PageExtractionStatus.SUCCEEDED
    assert page_3.status == PageExtractionStatus.SUCCEEDED


def test_permanent_failure_does_not_stop_later_pages(worker_setup):
    worker, repository, create_job = worker_setup

    job, _ = create_job(page_count=3)

    document = FakeOpenedDocument(
        page_count=3,
        outcomes={
            2: PermanentExtractionError("Page is unreadable"),
        },
    )

    result = worker.process_pages(job.id, document, job.run_token)

    assert result == WorkerResult(
        processed_pages=3,
        succeeded_pages=2,
        retryable_failures=0,
        permanent_failures=1,
        skipped_pages=0,
    )

    assert document.extracted_pages == [1, 2, 3]

    page_2 = repository.get_page_by_number(job.id, 2)

    assert page_2.status == PageExtractionStatus.PERMANENT_FAILURE
    assert page_2.error_type == "PermanentExtractionError"
    assert page_2.error_message == "Page is unreadable"
    assert page_2.processing_started_at is None


def test_multiple_failure_types_are_recorded_independently(worker_setup):
    worker, repository, create_job = worker_setup

    job, _ = create_job(page_count=4)

    document = FakeOpenedDocument(
        page_count=4,
        outcomes={
            2: RetryableExtractionError("Temporary error"),
            3: PermanentExtractionError("Unreadable page"),
        },
    )

    result = worker.process_pages(job.id, document, job.run_token)

    assert result == WorkerResult(
        processed_pages=4,
        succeeded_pages=2,
        retryable_failures=1,
        permanent_failures=1,
        skipped_pages=0,
    )

    assert document.extracted_pages == [1, 2, 3, 4]

    assert (
        repository.get_page_by_number(job.id, 2).status
        == PageExtractionStatus.RETRYABLE_FAILURE
    )

    assert (
        repository.get_page_by_number(job.id, 3).status
        == PageExtractionStatus.PERMANENT_FAILURE
    )


# ---------------------------------------------------------
# Skipping ineligible pages
# ---------------------------------------------------------

def test_skips_already_succeeded_pages(worker_setup):
    worker, repository, create_job = worker_setup

    job, _ = create_job(
        page_count=3,
        page_overrides={
            1: {
                "status": PageExtractionStatus.SUCCEEDED,
                "text": "Previously extracted text",
                "method": "fake_extractor",
            },
        },
    )

    document = FakeOpenedDocument(page_count=3)

    result = worker.process_pages(job.id, document, job.run_token)

    assert result == WorkerResult(
        processed_pages=2,
        succeeded_pages=2,
        retryable_failures=0,
        permanent_failures=0,
        skipped_pages=1,
    )

    assert document.extracted_pages == [2, 3]

    page_1 = repository.get_page_by_number(job.id, 1)

    assert page_1.status == PageExtractionStatus.SUCCEEDED
    assert page_1.text == "Previously extracted text"
    assert page_1.attempt_count == 0


def test_skips_permanent_failure_and_needs_ocr_pages(worker_setup):
    worker, repository, create_job = worker_setup

    job, _ = create_job(
        page_count=3,
        page_overrides={
            1: {
                "status": PageExtractionStatus.PERMANENT_FAILURE,
                "error_type": "PermanentExtractionError",
                "error_message": "Unreadable page",
            },
            2: {
                "status": PageExtractionStatus.NEEDS_OCR,
            },
        },
    )

    document = FakeOpenedDocument(page_count=3)

    result = worker.process_pages(job.id, document, job.run_token)

    assert result == WorkerResult(
        processed_pages=1,
        succeeded_pages=1,
        retryable_failures=0,
        permanent_failures=0,
        skipped_pages=2,
    )

    assert document.extracted_pages == [3]

    assert (
        repository.get_page_by_number(job.id, 1).status
        == PageExtractionStatus.PERMANENT_FAILURE
    )

    assert (
        repository.get_page_by_number(job.id, 2).status
        == PageExtractionStatus.NEEDS_OCR
    )


# ---------------------------------------------------------
# Retry and recovery
# ---------------------------------------------------------

def test_retryable_failure_can_be_reprocessed(worker_setup):
    worker, repository, create_job = worker_setup

    job, _ = create_job(
        page_count=1,
        page_overrides={
            1: {
                "status": PageExtractionStatus.RETRYABLE_FAILURE,
                "error_type": "RetryableExtractionError",
                "error_message": "Previous temporary failure",
                "attempt_count": 1,
            },
        },
    )

    document = FakeOpenedDocument(page_count=1)

    result = worker.process_pages(job.id, document, job.run_token)

    page = repository.get_page_by_number(job.id, 1)

    assert result.succeeded_pages == 1
    assert page.status == PageExtractionStatus.SUCCEEDED
    assert page.attempt_count == 2
    assert page.error_type is None
    assert page.error_message is None


def test_stale_processing_page_is_recovered(worker_setup):
    worker, repository, create_job = worker_setup

    old_timestamp = datetime.now(timezone.utc) - timedelta(hours=1)

    job, _ = create_job(
        page_count=1,
        page_overrides={
            1: {
                "status": PageExtractionStatus.PROCESSING,
                "attempt_count": 1,
                "processing_started_at": old_timestamp,
            },
        },
    )

    document = FakeOpenedDocument(page_count=1)

    result = worker.process_pages(job.id, document, job.run_token)

    page = repository.get_page_by_number(job.id, 1)

    assert result.succeeded_pages == 1
    assert page.status == PageExtractionStatus.SUCCEEDED
    assert page.attempt_count == 2
    assert page.processing_started_at is None


def test_recently_processing_page_is_skipped(worker_setup):
    worker, repository, create_job = worker_setup

    recent_timestamp = datetime.now(timezone.utc)

    job, _ = create_job(
        page_count=1,
        page_overrides={
            1: {
                "status": PageExtractionStatus.PROCESSING,
                "attempt_count": 1,
                "processing_started_at": recent_timestamp,
            },
        },
    )

    document = FakeOpenedDocument(page_count=1)

    result = worker.process_pages(job.id, document, job.run_token)

    page = repository.get_page_by_number(job.id, 1)

    assert result == WorkerResult(
        processed_pages=0,
        succeeded_pages=0,
        retryable_failures=0,
        permanent_failures=0,
        skipped_pages=1,
    )

    assert document.extracted_pages == []
    assert page.status == PageExtractionStatus.PROCESSING
    assert page.attempt_count == 1


# ---------------------------------------------------------
# Unexpected errors and persistence failures
# ---------------------------------------------------------

def test_unexpected_exception_propagates_and_page_remains_processing(
    worker_setup,
):
    worker, repository, create_job = worker_setup

    job, _ = create_job(page_count=2)

    document = FakeOpenedDocument(
        page_count=2,
        outcomes={
            1: RuntimeError("Unexpected programming error"),
        },
    )

    with pytest.raises(
        RuntimeError,
        match="Unexpected programming error",
    ):
        worker.process_pages(job.id, document, job.run_token)

    page_1 = repository.get_page_by_number(job.id, 1)
    page_2 = repository.get_page_by_number(job.id, 2)

    assert page_1.status == PageExtractionStatus.PROCESSING
    assert page_1.attempt_count == 1
    assert page_1.processing_started_at is not None

    # The worker stopped after the unexpected exception.
    assert page_2.status == PageExtractionStatus.PENDING
    assert document.extracted_pages == [1]


def test_persistence_failure_propagates_and_page_remains_processing(
    worker_setup,
    monkeypatch,
):
    worker, repository, create_job = worker_setup

    job, _ = create_job(page_count=1)
    document = FakeOpenedDocument(page_count=1)

    def fake_save_page_result(page, run_token):
        return False

    monkeypatch.setattr(repository, "save_page_result", fake_save_page_result)

    with pytest.raises(
        RuntimeError,
        match="Could not persist extraction result",
    ):
        worker.process_pages(job.id, document, job.run_token)

    page = repository.get_page_by_number(job.id, 1)

    assert page.status == PageExtractionStatus.PROCESSING
    assert page.attempt_count == 1
    assert page.processing_started_at is not None


# ---------------------------------------------------------
# Input and document validation
# ---------------------------------------------------------

def test_empty_document_returns_zero_counts(worker_setup):
    worker, _, create_job = worker_setup

    job, _ = create_job(page_count=0)
    document = FakeOpenedDocument(page_count=0)

    result = worker.process_pages(job.id, document, job.run_token)

    assert result == WorkerResult(
        processed_pages=0,
        succeeded_pages=0,
        retryable_failures=0,
        permanent_failures=0,
        skipped_pages=0,
    )

    assert document.extracted_pages == []


def test_page_record_count_must_match_document(worker_setup):
    worker, _, create_job = worker_setup

    job, _ = create_job(page_count=2)
    document = FakeOpenedDocument(page_count=3)

    with pytest.raises(
        ValueError,
        match="Page records do not match",
    ):
        worker.process_pages(job.id, document, job.run_token)

    assert document.extracted_pages == []


def test_invalid_job_id_is_rejected(worker_setup):
    worker, _, _ = worker_setup

    document = FakeOpenedDocument(page_count=0)

    with pytest.raises(TypeError, match="job_id must be a UUID"):
        worker.process_pages("not-a-uuid", document, uuid4())


def test_invalid_recovery_timeout_type_is_rejected(
    worker_setup,
    extraction_db_path,
):
    _, repository, _ = worker_setup

    with pytest.raises(TypeError, match="recovery_timeout must be a timedelta"):
        ExtractionWorker(repository, recovery_timeout=300)


@pytest.mark.parametrize(
    "timeout",
    [
        timedelta(0),
        timedelta(seconds=-1),
    ],
)
def test_non_positive_recovery_timeout_is_rejected(
    worker_setup,
    timeout,
):
    _, repository, _ = worker_setup

    with pytest.raises(ValueError, match="recovery_timeout must be positive"):
        ExtractionWorker(repository, recovery_timeout=timeout)


# ---------------------------------------------------------
# Run ownership (fencing)
# ---------------------------------------------------------

from researchvault.extraction.exceptions import (  # noqa: E402
    ExtractionFinalizedError,
    StaleRunError,
)


class HookedDocument(FakeOpenedDocument):
    """Runs a callback while a given page is being extracted."""

    def __init__(self, page_count, hook_page, hook):
        super().__init__(page_count)
        self.hook_page = hook_page
        self.hook = hook

    def extract_page(self, page_number):
        if page_number == self.hook_page:
            self.hook()

        return super().extract_page(page_number)


@pytest.fixture
def job_repository(extraction_db_path):
    return ExtractionJobRepository(extraction_db_path)


def take_over(job_repository, job):
    """Expire the job's claim and give it to another run."""
    return job_repository.claim_run(
        job.id,
        timedelta(minutes=30),
        now=datetime.now(timezone.utc) + timedelta(hours=2),
    )


def test_invalid_run_token_is_rejected(worker_setup):
    worker, _, create_job = worker_setup
    job, _ = create_job(page_count=1)

    with pytest.raises(TypeError, match="run_token must be a UUID"):
        worker.process_pages(job.id, FakeOpenedDocument(page_count=1), str(job.run_token))


def test_wrong_run_token_cannot_process_pages(worker_setup):
    worker, repository, create_job = worker_setup
    job, _ = create_job(page_count=2)
    document = FakeOpenedDocument(page_count=2)

    with pytest.raises(StaleRunError):
        worker.process_pages(job.id, document, uuid4())

    assert document.extracted_pages == []
    assert repository.get_page_by_number(job.id, 1).status == PageExtractionStatus.PENDING


def test_run_that_lost_its_claim_before_starting_does_not_skip_silently(
    worker_setup, job_repository
):
    worker, repository, create_job = worker_setup
    job, _ = create_job(page_count=2)
    take_over(job_repository, job)
    document = FakeOpenedDocument(page_count=2)

    # A stale run must fail loudly, not report every page as "skipped".
    with pytest.raises(StaleRunError):
        worker.process_pages(job.id, document, job.run_token)

    assert document.extracted_pages == []


def test_stale_worker_cannot_persist_a_result_after_takeover(
    worker_setup, job_repository
):
    worker, repository, create_job = worker_setup
    job, _ = create_job(page_count=3)

    document = HookedDocument(
        page_count=3,
        hook_page=1,
        hook=lambda: take_over(job_repository, job),
    )

    with pytest.raises(StaleRunError):
        worker.process_pages(job.id, document, job.run_token)

    page_1 = repository.get_page_by_number(job.id, 1)
    page_2 = repository.get_page_by_number(job.id, 2)

    # The result of the stale worker was not written, and it did not continue.
    assert page_1.status == PageExtractionStatus.PROCESSING
    assert page_1.text is None
    assert page_2.status == PageExtractionStatus.PENDING
    assert document.extracted_pages == [1]


def test_stale_worker_cannot_persist_a_page_failure_after_takeover(
    worker_setup, job_repository
):
    worker, repository, create_job = worker_setup
    job, _ = create_job(page_count=1)

    def take_over_then_fail():
        take_over(job_repository, job)
        raise RetryableExtractionError("temporary glitch")

    document = HookedDocument(page_count=1, hook_page=1, hook=take_over_then_fail)

    with pytest.raises(StaleRunError):
        worker.process_pages(job.id, document, job.run_token)

    page = repository.get_page_by_number(job.id, 1)
    assert page.status == PageExtractionStatus.PROCESSING
    assert page.error_type is None


def test_new_owner_can_process_pages_after_takeover(worker_setup, job_repository):
    worker, repository, create_job = worker_setup
    job, _ = create_job(page_count=2)
    new_owner = take_over(job_repository, job)
    document = FakeOpenedDocument(page_count=2)

    result = worker.process_pages(job.id, document, new_owner.run_token)

    assert result.succeeded_pages == 2


def test_worker_cannot_process_a_finalized_job(worker_setup, job_repository):
    worker, repository, create_job = worker_setup
    job, _ = create_job(page_count=1)
    worker.process_pages(job.id, FakeOpenedDocument(page_count=1), job.run_token)
    job_repository.finalize_run(job.id, job.run_token)

    document = FakeOpenedDocument(page_count=1)

    with pytest.raises(ExtractionFinalizedError):
        worker.process_pages(job.id, document, job.run_token)

    assert document.extracted_pages == []
    assert repository.get_page_by_number(job.id, 1).status == PageExtractionStatus.SUCCEEDED
