import sqlite3
from dataclasses import replace

import pytest

from researchvault.extraction.exceptions import (
    ExtractionFinalizedError,
    StaleRunError,
)
from researchvault.models.extraction_enums import ExtractionJobStatus
from researchvault.repositories.extraction_job_repository import (
    ExtractionJobRepository,
)
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from researchvault.models.extraction_enums import PageExtractionStatus
from researchvault.repositories.page_extraction_repository import PageExtractionRepository
from tests.extraction_helpers import RUN_TIMEOUT, T0, add_pages

# This module has always carried a copy of the job repository tests. They are
# kept (converted to the generation-based API, which now lives in
# test_extraction_job_repository.py) by importing them together with the
# fixtures they use; pytest collects them in this module as well.
from tests.test_extraction_job_repository import (  # noqa: F401
    TestConnectionOwnership,
    TestCreateNextGeneration,
    TestRetrieval,
    TestRunOperations,
    claimed_job,
    new_job,
)

S = PageExtractionStatus


@pytest.fixture
def job_repository(extraction_db_path):
    return ExtractionJobRepository(extraction_db_path)

@pytest.fixture
def page_repository(extraction_db_path):
    return PageExtractionRepository(extraction_db_path)


@pytest.fixture
def persisted_job(job_repository, make_extraction_job):
    """A job that is owned by a run (status PROCESSING, with a run token)."""
    job = job_repository.create_next_generation(make_extraction_job())
    return job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)


class TestPageRecovery:

    def test_claims_pending_page(
        self,
        page_repository,
        persisted_job,
        make_page_extraction,
    ):
        page = make_page_extraction(persisted_job.id, 1)
        page_repository.create_or_get(page)

        now = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)

        result = page_repository.claim_page_for_processing(
            page_id=page.id,
            recovery_timeout=timedelta(minutes=5),
            run_token=persisted_job.run_token,
            now=now,
        )

        assert result is not None
        assert result.status == PageExtractionStatus.PROCESSING
        assert result.processing_started_at == now
        assert result.attempt_count == 1

    def test_does_not_claim_active_processing_page(
        self,
        page_repository,
        persisted_job,
        make_page_extraction,
    ):
        started_at = datetime.now(timezone.utc)

        page = make_page_extraction(
            persisted_job.id,
            1,
            status=PageExtractionStatus.PROCESSING,
            processing_started_at=started_at,
        )

        page_repository.create_or_get(page)

        now = started_at + timedelta(minutes=2)

        result = page_repository.claim_page_for_processing(
            page.id,
            recovery_timeout=timedelta(minutes=5),
            run_token=persisted_job.run_token,
            now=now,
        )

        assert result is None

        persisted = page_repository.get_page_by_id(page.id)

        assert persisted.status == PageExtractionStatus.PROCESSING
        assert persisted.processing_started_at == started_at
        assert persisted.attempt_count == 0

    def test_reclaims_abandoned_processing_page(
        self,
        page_repository,
        persisted_job,
        make_page_extraction,
    ):
        started_at = datetime(
            2026, 12, 20, 10, 0, tzinfo=timezone.utc
        )

        page = make_page_extraction(
            persisted_job.id,
            1,
            status=PageExtractionStatus.PROCESSING,
            processing_started_at=started_at,
            attempt_count=1,
        )

        page_repository.create_or_get(page)

        now = started_at + timedelta(minutes=6)

        result = page_repository.claim_page_for_processing(
            page.id,
            recovery_timeout=timedelta(minutes=5),
            run_token=persisted_job.run_token,
            now=now,
        )

        assert result is not None
        assert result.status == PageExtractionStatus.PROCESSING
        assert result.processing_started_at == now
        assert result.attempt_count == 2

    def test_reclaims_at_exact_timeout_boundary(
        self,
        page_repository,
        persisted_job,
        make_page_extraction,
    ):
        started_at = datetime(
            2026, 12, 20, 10, 0, tzinfo=timezone.utc
        )

        page = make_page_extraction(
            persisted_job.id,
            1,
            status=PageExtractionStatus.PROCESSING,
            processing_started_at=started_at,
            attempt_count=1,
        )

        page_repository.create_or_get(page)

        now = started_at + timedelta(minutes=5)

        result = page_repository.claim_page_for_processing(
            page.id,
            recovery_timeout=timedelta(minutes=5),
            run_token=persisted_job.run_token,
            now=now,
        )

        assert result is not None
        assert result.processing_started_at == now
        assert result.attempt_count == 2

    def test_claims_retryable_failure(
        self,
        page_repository,
        persisted_job,
        make_page_extraction,
    ):
        page = make_page_extraction(
            persisted_job.id,
            1,
            status=PageExtractionStatus.RETRYABLE_FAILURE,
            error_type="ResourceAllocationError",
            error_message="Insufficient memory",
            attempt_count=1,
        )

        page_repository.create_or_get(page)

        now = datetime(
            2026, 12, 20, 10, 0, tzinfo=timezone.utc
        )

        result = page_repository.claim_page_for_processing(
            page.id,
            recovery_timeout=timedelta(minutes=5),
            run_token=persisted_job.run_token,
            now=now,
        )

        assert result is not None
        assert result.status == PageExtractionStatus.PROCESSING
        assert result.error_type is None
        assert result.error_message is None
        assert result.attempt_count == 2

    def test_does_not_claim_permanent_failure(
        self,
        page_repository,
        persisted_job,
        make_page_extraction,
    ):
        page = make_page_extraction(
            persisted_job.id,
            1,
            status=PageExtractionStatus.PERMANENT_FAILURE,
            error_type="UnreadablePageError",
            error_message="Page cannot be read",
        )

        page_repository.create_or_get(page)

        now = datetime(
            2026, 12, 20, 10, 0, tzinfo=timezone.utc
        )

        result = page_repository.claim_page_for_processing(
            page.id,
            recovery_timeout=timedelta(minutes=5),
            run_token=persisted_job.run_token,
            now=now,
        )

        assert result is None

    def test_does_not_claim_needs_ocr_page(
        self,
        page_repository,
        persisted_job,
        make_page_extraction,
    ):
        page = make_page_extraction(
            persisted_job.id,
            1,
            status=PageExtractionStatus.NEEDS_OCR,
        )

        page_repository.create_or_get(page)

        now = datetime(
            2026, 12, 20, 10, 0, tzinfo=timezone.utc
        )

        result = page_repository.claim_page_for_processing(
            page.id,
            recovery_timeout=timedelta(minutes=5),
            run_token=persisted_job.run_token,
            now=now,
        )

        assert result is None

    def test_does_not_claim_nonexistent_page(
        self,
        page_repository,
    ):
        result = page_repository.claim_page_for_processing(
            uuid4(),
            recovery_timeout=timedelta(minutes=5),
            run_token=uuid4(),
        )

        assert result is None

    def test_rejects_zero_recovery_timeout(
        self,
        page_repository,
    ):
        with pytest.raises(ValueError):
            page_repository.claim_page_for_processing(
                uuid4(),
                recovery_timeout=timedelta(0),
                run_token=uuid4(),
            )

    def test_rejects_negative_recovery_timeout(
        self,
        page_repository,
    ):
        with pytest.raises(ValueError):
            page_repository.claim_page_for_processing(
                uuid4(),
                recovery_timeout=timedelta(minutes=-1),
                run_token=uuid4(),
            )

    def test_rejects_naive_now(
        self,
        page_repository,
    ):
        with pytest.raises(ValueError):
            page_repository.claim_page_for_processing(
                uuid4(),
                recovery_timeout=timedelta(minutes=5),
                run_token=uuid4(),
                now=datetime(2026, 12, 20, 10, 0),
            )



# ---------------------------------------------------------------------------
# Run ownership, finalization and initialization
# ---------------------------------------------------------------------------

PAGE_TIMEOUT = timedelta(minutes=5)


def take_over(job_repository, job):
    """Let `job`'s claim expire and hand it to a new run; returns the new job."""
    return job_repository.claim_run(
        job.id, RUN_TIMEOUT, now=T0 + RUN_TIMEOUT + timedelta(minutes=1)
    )


def processing_page(page_repository, make_page_extraction, job, run_token, number=1):
    """Create a pending page and claim it; returns the claimed page."""
    page = page_repository.create_or_get(
        make_page_extraction(job_id=job.id, page_number=number)
    )
    return page_repository.claim_page_for_processing(
        page.id, PAGE_TIMEOUT, run_token, now=T0
    )


def result_of(page, **overrides):
    values = {
        "status": S.SUCCEEDED,
        "text": "extracted",
        "method": "fake_extractor",
        "processing_started_at": None,
    }
    values.update(overrides)
    return replace(page, **values)


class TestInitializePages:

    def test_creates_pending_records_for_every_page(
        self, page_repository, persisted_job
    ):
        page_repository.initialize_pages(persisted_job.id, persisted_job.run_token, 4)

        pages = page_repository.get_pages_by_job_id(persisted_job.id)

        assert [page.page_number for page in pages] == [1, 2, 3, 4]
        assert all(page.status == S.PENDING for page in pages)
        assert all(page.attempt_count == 0 for page in pages)
        assert all(page.text is None for page in pages)

    def test_zero_pages_creates_nothing(self, page_repository, persisted_job):
        page_repository.initialize_pages(persisted_job.id, persisted_job.run_token, 0)

        assert page_repository.get_pages_by_job_id(persisted_job.id) == []

    def test_is_safe_to_repeat_and_never_modifies_existing_records(
        self, page_repository, make_page_extraction, persisted_job
    ):
        existing = add_pages(
            page_repository,
            make_page_extraction,
            persisted_job.id,
            [S.SUCCEEDED, S.PERMANENT_FAILURE],
        )

        page_repository.initialize_pages(persisted_job.id, persisted_job.run_token, 3)
        page_repository.initialize_pages(persisted_job.id, persisted_job.run_token, 3)

        pages = page_repository.get_pages_by_job_id(persisted_job.id)

        assert pages[:2] == existing
        assert pages[2].page_number == 3
        assert pages[2].status == S.PENDING
        assert len(pages) == 3

    def test_requires_the_current_run_token(self, page_repository, persisted_job):
        with pytest.raises(StaleRunError):
            page_repository.initialize_pages(persisted_job.id, uuid4(), 3)

        assert page_repository.get_pages_by_job_id(persisted_job.id) == []

    def test_stale_run_cannot_initialize_pages_after_takeover(
        self, page_repository, job_repository, persisted_job
    ):
        take_over(job_repository, persisted_job)

        with pytest.raises(StaleRunError):
            page_repository.initialize_pages(
                persisted_job.id, persisted_job.run_token, 3
            )

        assert page_repository.get_pages_by_job_id(persisted_job.id) == []

    def test_cannot_initialize_pages_of_a_finalized_job(
        self, page_repository, job_repository, persisted_job
    ):
        job_repository.set_total_pages(persisted_job.id, persisted_job.run_token, 0)
        job_repository.finalize_run(persisted_job.id, persisted_job.run_token)

        with pytest.raises(ExtractionFinalizedError):
            page_repository.initialize_pages(
                persisted_job.id, persisted_job.run_token, 2
            )

        assert page_repository.get_pages_by_job_id(persisted_job.id) == []

    def test_unknown_job_is_rejected(self, page_repository):
        from researchvault.extraction.exceptions import ExtractionJobNotFoundError

        with pytest.raises(ExtractionJobNotFoundError):
            page_repository.initialize_pages(uuid4(), uuid4(), 2)

    @pytest.mark.parametrize("count", [1.5, "2", True, None])
    def test_page_count_must_be_an_integer(
        self, page_repository, persisted_job, count
    ):
        with pytest.raises(TypeError):
            page_repository.initialize_pages(
                persisted_job.id, persisted_job.run_token, count
            )

    def test_page_count_cannot_be_negative(self, page_repository, persisted_job):
        with pytest.raises(ValueError):
            page_repository.initialize_pages(
                persisted_job.id, persisted_job.run_token, -1
            )

    def test_is_all_or_nothing_inside_one_transaction(
        self, page_repository, persisted_job, extraction_db_path
    ):
        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            conn.execute("BEGIN")
            page_repository.initialize_pages(
                persisted_job.id, persisted_job.run_token, 3, connection=conn
            )
            assert conn.in_transaction
            conn.rollback()
        finally:
            conn.close()

        assert page_repository.get_pages_by_job_id(persisted_job.id) == []


class TestFencedClaim:

    def test_stale_run_cannot_claim_pages(
        self, page_repository, job_repository, make_page_extraction, persisted_job
    ):
        page = page_repository.create_or_get(
            make_page_extraction(job_id=persisted_job.id, page_number=1)
        )
        take_over(job_repository, persisted_job)

        with pytest.raises(StaleRunError):
            page_repository.claim_page_for_processing(
                page.id, PAGE_TIMEOUT, persisted_job.run_token, now=T0
            )

        assert page_repository.get_page_by_id(page.id) == page

    def test_wrong_token_cannot_claim_pages(
        self, page_repository, make_page_extraction, persisted_job
    ):
        page = page_repository.create_or_get(
            make_page_extraction(job_id=persisted_job.id, page_number=1)
        )

        with pytest.raises(StaleRunError):
            page_repository.claim_page_for_processing(
                page.id, PAGE_TIMEOUT, uuid4(), now=T0
            )

        assert page_repository.get_page_by_id(page.id).status == S.PENDING

    def test_new_owner_can_claim_after_takeover(
        self, page_repository, job_repository, make_page_extraction, persisted_job
    ):
        page = page_repository.create_or_get(
            make_page_extraction(job_id=persisted_job.id, page_number=1)
        )
        new_owner = take_over(job_repository, persisted_job)

        claimed = page_repository.claim_page_for_processing(
            page.id, PAGE_TIMEOUT, new_owner.run_token, now=T0
        )

        assert claimed.status == S.PROCESSING

    def test_pages_of_a_released_job_cannot_be_claimed(
        self, page_repository, job_repository, make_page_extraction, persisted_job
    ):
        page = page_repository.create_or_get(
            make_page_extraction(job_id=persisted_job.id, page_number=1)
        )
        job_repository.complete_run(persisted_job.id, persisted_job.run_token)

        with pytest.raises(StaleRunError):
            page_repository.claim_page_for_processing(
                page.id, PAGE_TIMEOUT, persisted_job.run_token, now=T0
            )

    def test_finalized_job_pages_cannot_be_claimed(
        self, page_repository, job_repository, make_page_extraction, persisted_job
    ):
        job_repository.set_total_pages(persisted_job.id, persisted_job.run_token, 1)
        [page] = add_pages(
            page_repository, make_page_extraction, persisted_job.id, [S.SUCCEEDED]
        )
        job_repository.finalize_run(persisted_job.id, persisted_job.run_token)

        with pytest.raises(ExtractionFinalizedError):
            page_repository.claim_page_for_processing(
                page.id, PAGE_TIMEOUT, persisted_job.run_token, now=T0
            )

        assert page_repository.get_page_by_id(page.id) == page

    def test_ineligible_page_of_an_owned_job_is_none_not_an_error(
        self, page_repository, make_page_extraction, persisted_job
    ):
        [page] = add_pages(
            page_repository, make_page_extraction, persisted_job.id, [S.SUCCEEDED]
        )

        assert (
            page_repository.claim_page_for_processing(
                page.id, PAGE_TIMEOUT, persisted_job.run_token, now=T0
            )
            is None
        )

    def test_token_must_be_a_uuid(self, page_repository):
        with pytest.raises(TypeError):
            page_repository.claim_page_for_processing(
                uuid4(), PAGE_TIMEOUT, "not-a-uuid"
            )


class TestSavePageResult:

    def test_saves_a_success(
        self, page_repository, make_page_extraction, persisted_job
    ):
        page = processing_page(
            page_repository, make_page_extraction, persisted_job, persisted_job.run_token
        )

        saved = page_repository.save_page_result(
            result_of(page), persisted_job.run_token
        )

        persisted = page_repository.get_page_by_id(page.id)

        assert saved is True
        assert persisted.status == S.SUCCEEDED
        assert persisted.text == "extracted"
        assert persisted.method == "fake_extractor"
        assert persisted.attempt_count == 1
        assert persisted.processing_started_at is None

    @pytest.mark.parametrize(
        "status", [S.RETRYABLE_FAILURE, S.PERMANENT_FAILURE]
    )
    def test_saves_failures_with_error_details(
        self, page_repository, make_page_extraction, persisted_job, status
    ):
        page = processing_page(
            page_repository, make_page_extraction, persisted_job, persisted_job.run_token
        )

        page_repository.save_page_result(
            result_of(
                page,
                status=status,
                text=None,
                method=None,
                error_type="TimeoutError",
                error_message="took too long",
            ),
            persisted_job.run_token,
        )

        persisted = page_repository.get_page_by_id(page.id)

        assert persisted.status == status
        assert persisted.error_type == "TimeoutError"
        assert persisted.error_message == "took too long"

    @pytest.mark.parametrize("status", [S.PENDING, S.PROCESSING])
    def test_only_result_statuses_can_be_saved(
        self, page_repository, make_page_extraction, persisted_job, status
    ):
        page = processing_page(
            page_repository, make_page_extraction, persisted_job, persisted_job.run_token
        )
        extra = (
            {"processing_started_at": T0}
            if status == S.PROCESSING
            else {"processing_started_at": None}
        )

        with pytest.raises(ValueError, match="result status"):
            page_repository.save_page_result(
                replace(page, status=status, **extra), persisted_job.run_token
            )

    def test_only_a_processing_page_can_receive_a_result(
        self, page_repository, make_page_extraction, persisted_job
    ):
        [page] = add_pages(
            page_repository, make_page_extraction, persisted_job.id, [S.PENDING]
        )

        saved = page_repository.save_page_result(
            result_of(page), persisted_job.run_token
        )

        assert saved is False
        assert page_repository.get_page_by_id(page.id).status == S.PENDING

    def test_unknown_page_returns_false(
        self, page_repository, make_page_extraction, persisted_job
    ):
        ghost = make_page_extraction(
            job_id=persisted_job.id, page_number=1, status=S.SUCCEEDED,
            text="x", method="m",
        )

        assert (
            page_repository.save_page_result(ghost, persisted_job.run_token) is False
        )

    def test_stale_worker_cannot_persist_after_takeover(
        self, page_repository, job_repository, make_page_extraction, persisted_job
    ):
        page = processing_page(
            page_repository, make_page_extraction, persisted_job, persisted_job.run_token
        )
        take_over(job_repository, persisted_job)

        with pytest.raises(StaleRunError):
            page_repository.save_page_result(
                result_of(page), persisted_job.run_token
            )

        persisted = page_repository.get_page_by_id(page.id)
        assert persisted.status == S.PROCESSING
        assert persisted.text is None

    def test_wrong_token_cannot_persist(
        self, page_repository, make_page_extraction, persisted_job
    ):
        page = processing_page(
            page_repository, make_page_extraction, persisted_job, persisted_job.run_token
        )

        with pytest.raises(StaleRunError):
            page_repository.save_page_result(result_of(page), uuid4())

        assert page_repository.get_page_by_id(page.id).status == S.PROCESSING

    def test_finalized_job_pages_cannot_be_written(
        self, page_repository, job_repository, make_page_extraction, persisted_job
    ):
        job_repository.set_total_pages(persisted_job.id, persisted_job.run_token, 1)
        [page] = add_pages(
            page_repository, make_page_extraction, persisted_job.id, [S.SUCCEEDED]
        )
        job_repository.finalize_run(persisted_job.id, persisted_job.run_token)

        with pytest.raises(ExtractionFinalizedError):
            page_repository.save_page_result(
                result_of(page, text="tampered"), persisted_job.run_token
            )

        assert page_repository.get_page_by_id(page.id).text == "page text"

    def test_page_identity_is_immutable(
        self, page_repository, make_page_extraction, persisted_job
    ):
        page = processing_page(
            page_repository, make_page_extraction, persisted_job, persisted_job.run_token
        )

        page_repository.save_page_result(
            result_of(page, page_number=99, job_id=uuid4()),
            persisted_job.run_token,
        )

        persisted = page_repository.get_page_by_id(page.id)
        assert persisted.page_number == 1
        assert persisted.job_id == persisted_job.id

    def test_token_must_be_a_uuid(
        self, page_repository, make_page_extraction, persisted_job
    ):
        page = processing_page(
            page_repository, make_page_extraction, persisted_job, persisted_job.run_token
        )

        with pytest.raises(TypeError):
            page_repository.save_page_result(result_of(page), "token")


class TestFinalizedGenerationIsImmutable:
    """Creating or removing pages of a finalized job through the repository."""

    @pytest.fixture
    def frozen_job(
        self, page_repository, job_repository, make_page_extraction, persisted_job
    ):
        job_repository.set_total_pages(persisted_job.id, persisted_job.run_token, 2)
        pages = add_pages(
            page_repository,
            make_page_extraction,
            persisted_job.id,
            [S.SUCCEEDED, S.PERMANENT_FAILURE],
        )
        frozen = job_repository.finalize_run(persisted_job.id, persisted_job.run_token)
        return frozen, pages

    def test_new_page_records_are_rejected(
        self, page_repository, make_page_extraction, frozen_job
    ):
        frozen, pages = frozen_job

        with pytest.raises(ExtractionFinalizedError):
            page_repository.create_or_get(
                make_page_extraction(job_id=frozen.id, page_number=3)
            )

        assert page_repository.get_pages_by_job_id(frozen.id) == pages

    def test_even_a_noop_insert_of_an_existing_page_is_rejected(
        self, page_repository, make_page_extraction, frozen_job
    ):
        """Any insert into a finalized job is refused, duplicate or not."""
        frozen, pages = frozen_job

        with pytest.raises(ExtractionFinalizedError):
            page_repository.create_or_get(
                make_page_extraction(job_id=frozen.id, page_number=1)
            )

        # Reading remains possible and shows the unchanged record.
        assert page_repository.get_page_by_number(frozen.id, 1) == pages[0]

    def test_raw_page_deletion_is_blocked_by_the_database(
        self, extraction_db_path, frozen_job
    ):
        frozen, pages = frozen_job
        conn = sqlite3.connect(extraction_db_path)

        try:
            with pytest.raises(sqlite3.IntegrityError, match="finalized"):
                conn.execute(
                    "DELETE FROM page_extractions WHERE job_id = ?", (str(frozen.id),)
                )
        finally:
            conn.close()


class TestPageConnectionOwnership:

    def test_fenced_claim_joins_the_callers_transaction(
        self, page_repository, make_page_extraction, persisted_job, extraction_db_path
    ):
        page = page_repository.create_or_get(
            make_page_extraction(job_id=persisted_job.id, page_number=1)
        )

        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            conn.execute("BEGIN")
            claimed = page_repository.claim_page_for_processing(
                page.id, PAGE_TIMEOUT, persisted_job.run_token, now=T0, connection=conn
            )
            assert claimed.status == S.PROCESSING
            assert conn.in_transaction

            conn.rollback()
        finally:
            conn.close()

        assert page_repository.get_page_by_id(page.id).status == S.PENDING

    def test_save_result_does_not_close_or_commit_a_supplied_connection(
        self, page_repository, make_page_extraction, persisted_job, extraction_db_path
    ):
        page = processing_page(
            page_repository, make_page_extraction, persisted_job, persisted_job.run_token
        )

        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            conn.execute("BEGIN")
            page_repository.save_page_result(
                result_of(page), persisted_job.run_token, connection=conn
            )
            conn.rollback()

            assert conn.execute("SELECT 1").fetchone()[0] == 1
        finally:
            conn.close()

        assert page_repository.get_page_by_id(page.id).status == S.PROCESSING

    def test_rejected_write_leaves_the_supplied_connection_usable(
        self, page_repository, make_page_extraction, persisted_job, extraction_db_path
    ):
        page = processing_page(
            page_repository, make_page_extraction, persisted_job, persisted_job.run_token
        )

        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            with pytest.raises(StaleRunError):
                page_repository.save_page_result(
                    result_of(page), uuid4(), connection=conn
                )

            assert conn.execute("SELECT 1").fetchone()[0] == 1
        finally:
            conn.close()
