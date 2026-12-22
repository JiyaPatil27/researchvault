
import sqlite3
from dataclasses import replace

import pytest

from researchvault.models.extraction_enums import ExtractionJobStatus
from researchvault.repositories.extraction_job_repository import (
    ExtractionJobRepository,
)
from datetime import datetime, timedelta, timezone


from researchvault.models.extraction_enums import PageExtractionStatus
from researchvault.repositories.page_extraction_repository import PageExtractionRepository


@pytest.fixture
def job_repository(extraction_db_path):
    return ExtractionJobRepository(extraction_db_path)

@pytest.fixture
def page_repository(extraction_db_path):
    return PageExtractionRepository(extraction_db_path)


@pytest.fixture
def persisted_job(job_repository, make_extraction_job):
    job = make_extraction_job(
        status=ExtractionJobStatus.PROCESSING
    )
    return job_repository.create_or_get(job)


class TestCreateOrGet:

    def test_creates_new_job(
        self,
        job_repository,
        make_extraction_job,
    ):
        job = make_extraction_job()

        result = job_repository.create_or_get(job)

        assert result.id == job.id
        assert result.content_id == job.content_id
        assert result.extractor_name == job.extractor_name
        assert result.extractor_version == job.extractor_version
        assert result.config_hash == job.config_hash
        assert result.status == ExtractionJobStatus.PENDING

    def test_returns_existing_job_for_same_identity(
        self,
        job_repository,
        make_extraction_job,
    ):
        first_job = make_extraction_job()
        second_job = make_extraction_job()

        first_result = job_repository.create_or_get(first_job)
        second_result = job_repository.create_or_get(second_job)

        assert first_result.id == second_result.id
        assert second_result.id == first_job.id

    def test_duplicate_creation_does_not_overwrite_existing_job(
        self,
        job_repository,
        make_extraction_job,
    ):
        first_job = make_extraction_job(
            status=ExtractionJobStatus.PROCESSING,
            total_pages=100,
        )

        job_repository.create_or_get(first_job)

        duplicate_job = make_extraction_job(
            status=ExtractionJobStatus.PENDING,
            total_pages=None,
        )

        result = job_repository.create_or_get(duplicate_job)

        assert result.id == first_job.id
        assert result.status == ExtractionJobStatus.PROCESSING
        assert result.total_pages == 100

    def test_different_extractor_version_creates_new_job(
        self,
        job_repository,
        make_extraction_job,
    ):
        first_job = make_extraction_job(
            extractor_version="1.0"
        )

        second_job = make_extraction_job(
            extractor_version="2.0"
        )

        first_result = job_repository.create_or_get(first_job)
        second_result = job_repository.create_or_get(second_job)

        assert first_result.id != second_result.id

    def test_different_extractor_name_creates_new_job(
        self,
        job_repository,
        make_extraction_job,
    ):
        first_job = make_extraction_job(
            extractor_name="pymupdf"
        )

        second_job = make_extraction_job(
            extractor_name="pdfplumber"
        )

        first_result = job_repository.create_or_get(first_job)
        second_result = job_repository.create_or_get(second_job)

        assert first_result.id != second_result.id

    def test_different_config_creates_new_job(
        self,
        job_repository,
        make_extraction_job,
    ):
        first_job = make_extraction_job(
            config_json='{"page_mode":"default"}'
        )

        second_job = make_extraction_job(
            config_json='{"page_mode":"layout"}'
        )

        first_result = job_repository.create_or_get(first_job)
        second_result = job_repository.create_or_get(second_job)

        assert first_result.id != second_result.id
        assert first_result.config_hash != second_result.config_hash


class TestRetrieval:

    def test_get_job_by_id(
        self,
        job_repository,
        make_extraction_job,
    ):
        job = make_extraction_job()
        job_repository.create_or_get(job)

        result = job_repository.get_job_by_id(job.id)

        assert result is not None
        assert result.id == job.id

    def test_get_job_by_identity(
        self,
        job_repository,
        make_extraction_job,
    ):
        job = make_extraction_job()
        job_repository.create_or_get(job)

        result = job_repository.get_job_by_identity(
            content_id=job.content_id,
            extractor_name=job.extractor_name,
            extractor_version=job.extractor_version,
            config_hash=job.config_hash,
        )

        assert result is not None
        assert result.id == job.id

    def test_get_nonexistent_job_returns_none(
        self,
        job_repository,
    ):
        result = job_repository.get_job_by_id(
            __import__("uuid").uuid4()
        )

        assert result is None

    def test_get_nonexistent_identity_returns_none(
        self,
        job_repository,
        make_extraction_job,
    ):
        job = make_extraction_job()

        result = job_repository.get_job_by_identity(
            content_id=job.content_id,
            extractor_name=job.extractor_name,
            extractor_version="unknown",
            config_hash=job.config_hash,
        )

        assert result is None


class TestUpdate:

    def test_updates_job_status_and_total_pages(
        self,
        job_repository,
        make_extraction_job,
    ):
        job = make_extraction_job()
        job_repository.create_or_get(job)

        updated_job = replace(
            job,
            status=ExtractionJobStatus.COMPLETED,
            total_pages=50,
        )

        result = job_repository.update_job(updated_job)

        assert result is True

        persisted = job_repository.get_job_by_id(job.id)

        assert persisted.status == ExtractionJobStatus.COMPLETED
        assert persisted.total_pages == 50

    def test_update_nonexistent_job_returns_false(
        self,
        job_repository,
        make_extraction_job,
    ):
        job = make_extraction_job()

        result = job_repository.update_job(job)

        assert result is False

    def test_update_does_not_change_job_identity(
        self,
        job_repository,
        make_extraction_job,
    ):
        job = make_extraction_job()
        job_repository.create_or_get(job)

        modified_job = replace(
            job,
            extractor_version="2.0",
            status=ExtractionJobStatus.COMPLETED,
        )

        assert job_repository.update_job(modified_job) is True

        persisted = job_repository.get_job_by_id(job.id)

        assert persisted.extractor_version == "1.0"
        assert persisted.status == ExtractionJobStatus.COMPLETED


class TestTransactionOwnership:

    def test_external_connection_is_not_closed(
        self,
        extraction_db_path,
        make_extraction_job,
    ):
        repository = ExtractionJobRepository(extraction_db_path)

        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            job = make_extraction_job()

            repository.create_or_get(job, connection=conn)

            # The repository must not close the supplied connection.
            row = conn.execute(
                "SELECT id FROM extraction_jobs WHERE id = ?",
                (str(job.id),),
            ).fetchone()

            assert row is not None

        finally:
            conn.close()

    def test_external_transaction_is_not_committed(
        self,
        extraction_db_path,
        make_extraction_job,
    ):
        repository = ExtractionJobRepository(extraction_db_path)

        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            conn.execute("BEGIN")

            job = make_extraction_job()

            repository.create_or_get(job, connection=conn)

            assert conn.in_transaction

            conn.rollback()

            result = repository.get_job_by_id(job.id)

            assert result is None

        finally:
            conn.close()

    def test_repository_owned_transaction_commits(
        self,
        job_repository,
        make_extraction_job,
    ):
        job = make_extraction_job()

        job_repository.create_or_get(job)

        # A separate connection can retrieve the committed record.
        result = job_repository.get_job_by_id(job.id)

        assert result is not None
        assert result.id == job.id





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
            now=now,
        )

        assert result is None

    def test_does_not_claim_nonexistent_page(
        self,
        page_repository,
    ):
        from uuid import uuid4

        result = page_repository.claim_page_for_processing(
            uuid4(),
            recovery_timeout=timedelta(minutes=5),
        )

        assert result is None

    def test_rejects_zero_recovery_timeout(
        self,
        page_repository,
    ):
        from uuid import uuid4

        with pytest.raises(ValueError):
            page_repository.claim_page_for_processing(
                uuid4(),
                recovery_timeout=timedelta(0),
            )

    def test_rejects_negative_recovery_timeout(
        self,
        page_repository,
    ):
        from uuid import uuid4

        with pytest.raises(ValueError):
            page_repository.claim_page_for_processing(
                uuid4(),
                recovery_timeout=timedelta(minutes=-1),
            )

    def test_rejects_naive_now(
        self,
        page_repository,
    ):
        from uuid import uuid4

        with pytest.raises(ValueError):
            page_repository.claim_page_for_processing(
                uuid4(),
                recovery_timeout=timedelta(minutes=5),
                now=datetime(2026, 12, 20, 10, 0),
            )

