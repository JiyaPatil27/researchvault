import sqlite3
import threading
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest

from researchvault.extraction.exceptions import (
    ExtractionAlreadyRunningError,
    ExtractionFinalizedError,
    ExtractionJobNotFoundError,
    ExtractionNotFinalizableError,
    StaleRunError,
    UnfinishedGenerationError,
)
from researchvault.models.extraction_enums import (
    ExtractionJobStatus,
    PageExtractionStatus,
)
from researchvault.repositories.extraction_job_repository import (
    ExtractionJobRepository,
)
from researchvault.repositories.page_extraction_repository import (
    PageExtractionRepository,
)
from tests.extraction_helpers import RUN_TIMEOUT, T0, add_pages

S = PageExtractionStatus


@pytest.fixture
def job_repository(extraction_db_path):
    return ExtractionJobRepository(extraction_db_path)


@pytest.fixture
def page_repository(extraction_db_path):
    return PageExtractionRepository(extraction_db_path)


@pytest.fixture
def new_job(job_repository, make_extraction_job):
    """Create the next generation of an identity (default identity)."""

    def _new_job(**overrides):
        return job_repository.create_next_generation(make_extraction_job(**overrides))

    return _new_job


@pytest.fixture
def claimed_job(job_repository, new_job):
    """A job owned by a run: returns the claimed job (with its run_token)."""

    def _claimed_job(**overrides):
        job = new_job(**overrides)
        return job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)

    return _claimed_job


def identity_of(job):
    return (
        job.content_id,
        job.extractor_name,
        job.extractor_version,
        job.config_hash,
    )


def finalized_generation(job_repository, page_repository, make_page_extraction, new_job):
    """Create, process and finalize one generation; returns the frozen job."""
    job = new_job()
    claimed = job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)
    job_repository.set_total_pages(job.id, claimed.run_token, 1)
    page_repository.initialize_pages(job.id, claimed.run_token, 1)
    page = page_repository.get_page_by_number(job.id, 1)
    page_repository.claim_page_for_processing(
        page.id, timedelta(minutes=5), claimed.run_token, now=T0
    )
    done = page_repository.get_page_by_number(job.id, 1)
    page_repository.save_page_result(
        replace(
            done,
            status=S.SUCCEEDED,
            text="text",
            method="m",
            processing_started_at=None,
        ),
        claimed.run_token,
    )
    return job_repository.finalize_run(job.id, claimed.run_token)


class TestCreateNextGeneration:

    def test_first_generation_is_one(self, new_job):
        job = new_job()

        assert job.generation == 1
        assert job.status == ExtractionJobStatus.PENDING
        assert job.total_pages is None
        assert job.run_token is None
        assert job.run_claimed_at is None
        assert job.finalized_at is None

    def test_persists_the_template_identity(self, new_job, make_extraction_job):
        template = make_extraction_job()

        job = new_job()

        assert job.content_id == template.content_id
        assert job.extractor_name == template.extractor_name
        assert job.extractor_version == template.extractor_version
        assert job.config_json == template.config_json
        assert job.config_hash == template.config_hash

    def test_second_generation_is_refused_while_first_is_unfinished(
        self, job_repository, new_job
    ):
        first = new_job()

        with pytest.raises(UnfinishedGenerationError):
            new_job()

        persisted = job_repository.get_job_by_id(first.id)
        assert persisted == first

    def test_refused_creation_does_not_overwrite_existing_job(
        self, job_repository, new_job
    ):
        first = new_job()
        claimed = job_repository.claim_run(first.id, RUN_TIMEOUT, now=T0)
        job_repository.set_total_pages(first.id, claimed.run_token, 100)

        with pytest.raises(UnfinishedGenerationError):
            new_job()

        persisted = job_repository.get_job_by_id(first.id)
        assert persisted.status == ExtractionJobStatus.PROCESSING
        assert persisted.total_pages == 100

    def test_next_generation_increments_after_finalization(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        first = finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )

        second = new_job()

        assert first.generation == 1
        assert second.generation == 2
        assert second.id != first.id

    def test_generations_keep_incrementing(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        generations = []
        for _ in range(3):
            frozen = finalized_generation(
                job_repository, page_repository, make_page_extraction, new_job
            )
            generations.append(frozen.generation)

        assert generations == [1, 2, 3]

    def test_caller_cannot_choose_the_generation(
        self, new_job
    ):
        job = new_job(generation=7)

        assert job.generation == 1

    @pytest.mark.parametrize(
        "overrides",
        [
            {"extractor_version": "2.0"},
            {"extractor_name": "pdfplumber"},
            {"config_json": '{"page_mode":"layout"}'},
        ],
    )
    def test_changed_identity_starts_at_generation_one(
        self, job_repository, new_job, overrides
    ):
        first = new_job()
        other = new_job(**overrides)

        assert first.generation == 1
        assert other.generation == 1
        assert other.id != first.id

    def test_different_config_gets_different_config_hash(self, new_job):
        first = new_job(config_json='{"page_mode":"default"}')
        second = new_job(config_json='{"page_mode":"layout"}')

        assert first.config_hash != second.config_hash

    @pytest.mark.parametrize(
        "overrides",
        [
            {"status": ExtractionJobStatus.PROCESSING},
            {"total_pages": 5},
        ],
    )
    def test_template_must_be_a_fresh_pending_job(self, new_job, overrides):
        with pytest.raises(ValueError, match="fresh pending job"):
            new_job(**overrides)

    def test_template_must_be_a_job(self, job_repository):
        with pytest.raises(TypeError):
            job_repository.create_next_generation("not a job")

    def test_unknown_content_is_a_foreign_key_error(
        self, job_repository, make_extraction_job
    ):
        with pytest.raises(sqlite3.IntegrityError):
            job_repository.create_next_generation(
                make_extraction_job(content_id=uuid4())
            )


class TestRetrieval:

    def test_get_job_by_id(self, job_repository, new_job):
        job = new_job()

        result = job_repository.get_job_by_id(job.id)

        assert result == job

    def test_get_job_by_identity_returns_the_requested_generation(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        first = finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )
        second = new_job()

        assert job_repository.get_job_by_identity(*identity_of(first), 1).id == first.id
        assert job_repository.get_job_by_identity(*identity_of(first), 2).id == second.id
        assert job_repository.get_job_by_identity(*identity_of(first), 3) is None

    def test_get_nonexistent_job_returns_none(self, job_repository):
        assert job_repository.get_job_by_id(uuid4()) is None

    def test_get_nonexistent_identity_returns_none(self, job_repository, new_job):
        job = new_job()

        result = job_repository.get_job_by_identity(
            content_id=job.content_id,
            extractor_name=job.extractor_name,
            extractor_version="unknown",
            config_hash=job.config_hash,
            generation=1,
        )

        assert result is None

    def test_latest_job_is_the_highest_generation(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        first = finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )
        second = new_job()

        assert job_repository.get_latest_job(*identity_of(first)).id == second.id

    def test_latest_job_is_none_for_unknown_identity(self, job_repository, new_job):
        job = new_job(extractor_version="1.0")

        assert (
            job_repository.get_latest_job(
                job.content_id, job.extractor_name, "9.9", job.config_hash
            )
            is None
        )

    def test_unfinished_job_is_the_one_to_resume(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        first = finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )
        assert job_repository.get_unfinished_job(*identity_of(first)) is None

        second = new_job()

        assert job_repository.get_unfinished_job(*identity_of(first)).id == second.id

    def test_latest_finalized_job_is_none_while_nothing_is_finalized(
        self, job_repository, new_job
    ):
        job = new_job()

        assert job_repository.get_latest_finalized_job(*identity_of(job)) is None

    def test_finalized_jobs_are_listed_oldest_first(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        first = finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )
        second = finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )
        third = new_job()  # unfinished: not listed

        finalized = job_repository.get_finalized_jobs(*identity_of(first))

        assert [job.id for job in finalized] == [first.id, second.id]
        assert third.id not in [job.id for job in finalized]
        assert (
            job_repository.get_latest_finalized_job(*identity_of(first)).id
            == second.id
        )


class TestClaim:

    def test_claim_marks_job_processing_and_issues_a_token(
        self, job_repository, new_job
    ):
        job = new_job()

        claimed = job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)

        assert claimed.id == job.id
        assert claimed.status == ExtractionJobStatus.PROCESSING
        assert claimed.run_token is not None
        assert claimed.run_claimed_at == T0
        assert claimed.finalized_at is None
        assert job_repository.get_job_by_id(job.id) == claimed

    def test_only_one_run_can_own_a_job(self, job_repository, new_job):
        job = new_job()

        first = job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)
        second = job_repository.claim_run(
            job.id, RUN_TIMEOUT, now=T0 + timedelta(minutes=1)
        )

        assert first is not None
        assert second is None
        assert job_repository.get_job_by_id(job.id).run_token == first.run_token

    def test_abandoned_run_can_be_reclaimed_after_the_timeout(
        self, job_repository, new_job
    ):
        job = new_job()
        first = job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)

        second = job_repository.claim_run(
            job.id, RUN_TIMEOUT, now=T0 + RUN_TIMEOUT + timedelta(seconds=1)
        )

        assert second is not None
        assert second.run_token != first.run_token
        assert job_repository.get_job_by_id(job.id).run_token == second.run_token

    def test_claim_is_reclaimable_at_the_exact_timeout_boundary(
        self, job_repository, new_job
    ):
        job = new_job()
        job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)

        assert job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0 + RUN_TIMEOUT)

    def test_claim_is_not_reclaimable_just_before_the_timeout(
        self, job_repository, new_job
    ):
        job = new_job()
        job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)

        just_before = T0 + RUN_TIMEOUT - timedelta(seconds=1)

        assert job_repository.claim_run(job.id, RUN_TIMEOUT, now=just_before) is None

    def test_released_job_can_be_claimed_again_immediately(
        self, job_repository, claimed_job
    ):
        job = claimed_job()
        job_repository.complete_run(job.id, job.run_token)

        again = job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)

        assert again is not None
        assert again.run_token != job.run_token

    def test_finalized_generation_cannot_be_claimed(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        frozen = finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )

        assert job_repository.claim_run(frozen.id, RUN_TIMEOUT, now=T0) is None
        assert job_repository.get_job_by_id(frozen.id) == frozen

    def test_finalized_generation_cannot_be_reclaimed_after_timeout(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        frozen = finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )

        later = T0 + RUN_TIMEOUT * 10

        assert job_repository.claim_run(frozen.id, RUN_TIMEOUT, now=later) is None

    def test_claiming_unknown_job_returns_none(self, job_repository):
        assert job_repository.claim_run(uuid4(), RUN_TIMEOUT) is None

    def test_rejects_non_positive_timeout(self, job_repository):
        with pytest.raises(ValueError):
            job_repository.claim_run(uuid4(), timedelta(0))

        with pytest.raises(ValueError):
            job_repository.claim_run(uuid4(), timedelta(minutes=-1))

    def test_rejects_non_timedelta_timeout(self, job_repository):
        with pytest.raises(TypeError):
            job_repository.claim_run(uuid4(), 30)

    def test_rejects_naive_now(self, job_repository):
        from datetime import datetime

        with pytest.raises(ValueError):
            job_repository.claim_run(
                uuid4(), RUN_TIMEOUT, now=datetime(2026, 12, 20, 10, 0)
            )


class TestRunOperations:

    def test_set_total_pages(self, job_repository, claimed_job):
        job = claimed_job()

        updated = job_repository.set_total_pages(job.id, job.run_token, 12)

        assert updated.total_pages == 12
        assert updated.run_token == job.run_token
        assert job_repository.get_job_by_id(job.id).total_pages == 12

    @pytest.mark.parametrize("value", [-1])
    def test_set_total_pages_rejects_negative(self, job_repository, claimed_job, value):
        job = claimed_job()

        with pytest.raises(ValueError):
            job_repository.set_total_pages(job.id, job.run_token, value)

    @pytest.mark.parametrize("value", [1.5, "3", True, None])
    def test_set_total_pages_rejects_non_integers(
        self, job_repository, claimed_job, value
    ):
        job = claimed_job()

        with pytest.raises(TypeError):
            job_repository.set_total_pages(job.id, job.run_token, value)

    def test_complete_run_releases_the_claim_without_finalizing(
        self, job_repository, claimed_job
    ):
        job = claimed_job()

        done = job_repository.complete_run(job.id, job.run_token)

        assert done.status == ExtractionJobStatus.COMPLETED
        assert done.run_token is None
        assert done.run_claimed_at is None
        assert done.finalized_at is None

    def test_fail_run_releases_the_claim_without_finalizing(
        self, job_repository, claimed_job
    ):
        job = claimed_job()

        failed = job_repository.fail_run(job.id, job.run_token)

        assert failed.status == ExtractionJobStatus.FAILED
        assert failed.run_token is None
        assert failed.finalized_at is None

    def test_release_run_keeps_the_status(self, job_repository, claimed_job):
        job = claimed_job()

        released = job_repository.release_run(job.id, job.run_token)

        assert released.status == ExtractionJobStatus.PROCESSING
        assert released.run_token is None

    def test_operations_do_not_change_job_identity(self, job_repository, claimed_job):
        job = claimed_job()

        done = job_repository.complete_run(job.id, job.run_token)

        assert (done.id, done.generation, done.config_hash) == (
            job.id,
            job.generation,
            job.config_hash,
        )
        assert done.extractor_version == job.extractor_version

    @pytest.mark.parametrize(
        "operation",
        [
            lambda repo, job, token: repo.set_total_pages(job.id, token, 3),
            lambda repo, job, token: repo.complete_run(job.id, token),
            lambda repo, job, token: repo.fail_run(job.id, token),
            lambda repo, job, token: repo.release_run(job.id, token),
            lambda repo, job, token: repo.finalize_run(job.id, token),
        ],
        ids=["set_total_pages", "complete_run", "fail_run", "release_run", "finalize_run"],
    )
    def test_operations_require_the_current_run_token(
        self, job_repository, claimed_job, operation
    ):
        job = claimed_job()
        before = job_repository.get_job_by_id(job.id)

        with pytest.raises(StaleRunError):
            operation(job_repository, job, uuid4())

        assert job_repository.get_job_by_id(job.id) == before

    @pytest.mark.parametrize(
        "operation",
        [
            lambda repo, job, token: repo.set_total_pages(job.id, token, 3),
            lambda repo, job, token: repo.complete_run(job.id, token),
            lambda repo, job, token: repo.fail_run(job.id, token),
            lambda repo, job, token: repo.finalize_run(job.id, token),
        ],
        ids=["set_total_pages", "complete_run", "fail_run", "finalize_run"],
    )
    def test_a_stale_run_cannot_act_after_reclamation(
        self, job_repository, new_job, operation
    ):
        job = new_job()
        old = job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)
        new = job_repository.claim_run(
            job.id, RUN_TIMEOUT, now=T0 + RUN_TIMEOUT + timedelta(minutes=1)
        )

        with pytest.raises(StaleRunError):
            operation(job_repository, job, old.run_token)

        # The new owner's state is untouched and it can still proceed.
        current = job_repository.get_job_by_id(job.id)
        assert current.run_token == new.run_token
        assert current.status == ExtractionJobStatus.PROCESSING
        assert job_repository.set_total_pages(job.id, new.run_token, 4).total_pages == 4

    def test_operations_on_a_released_job_are_rejected(
        self, job_repository, claimed_job
    ):
        job = claimed_job()
        job_repository.complete_run(job.id, job.run_token)

        with pytest.raises(StaleRunError):
            job_repository.complete_run(job.id, job.run_token)

    def test_operations_on_unknown_job_are_rejected(self, job_repository):
        with pytest.raises(ExtractionJobNotFoundError):
            job_repository.complete_run(uuid4(), uuid4())

    def test_run_token_must_be_a_uuid(self, job_repository, claimed_job):
        job = claimed_job()

        with pytest.raises(TypeError):
            job_repository.complete_run(job.id, str(job.run_token))

    def test_finalized_job_rejects_every_run_operation(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        frozen = finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )

        for operation in (
            lambda: job_repository.set_total_pages(frozen.id, uuid4(), 1),
            lambda: job_repository.complete_run(frozen.id, uuid4()),
            lambda: job_repository.fail_run(frozen.id, uuid4()),
            lambda: job_repository.release_run(frozen.id, uuid4()),
            lambda: job_repository.finalize_run(frozen.id, uuid4()),
        ):
            with pytest.raises(ExtractionFinalizedError):
                operation()

        assert job_repository.get_job_by_id(frozen.id) == frozen


class TestFinalizeRun:

    def prepared(self, job_repository, page_repository, make_page_extraction, claimed_job, statuses):
        job = claimed_job()
        job_repository.set_total_pages(job.id, job.run_token, len(statuses))
        add_pages(page_repository, make_page_extraction, job.id, statuses)
        return job

    def test_finalizes_when_every_page_is_terminal(
        self, job_repository, page_repository, make_page_extraction, claimed_job
    ):
        job = self.prepared(
            job_repository,
            page_repository,
            make_page_extraction,
            claimed_job,
            [S.SUCCEEDED, S.PERMANENT_FAILURE, S.NEEDS_OCR],
        )

        frozen = job_repository.finalize_run(job.id, job.run_token)

        assert frozen.is_finalized
        assert frozen.status == ExtractionJobStatus.COMPLETED
        assert frozen.finalization_reason is None
        assert frozen.run_token is None
        assert frozen.run_claimed_at is None
        assert job_repository.get_job_by_id(job.id) == frozen

    def test_empty_document_can_be_finalized(
        self, job_repository, page_repository, make_page_extraction, claimed_job
    ):
        job = self.prepared(
            job_repository, page_repository, make_page_extraction, claimed_job, []
        )

        assert job_repository.finalize_run(job.id, job.run_token).is_finalized

    @pytest.mark.parametrize(
        "statuses",
        [
            [S.SUCCEEDED, S.RETRYABLE_FAILURE],
            [S.SUCCEEDED, S.PENDING],
            [S.SUCCEEDED, S.PROCESSING],
        ],
        ids=["retryable", "pending", "processing"],
    )
    def test_unsettled_pages_prevent_finalization(
        self, job_repository, page_repository, make_page_extraction, claimed_job, statuses
    ):
        job = self.prepared(
            job_repository, page_repository, make_page_extraction, claimed_job, statuses
        )
        before = job_repository.get_job_by_id(job.id)

        with pytest.raises(ExtractionNotFinalizableError):
            job_repository.finalize_run(job.id, job.run_token)

        # Nothing changed: the run still owns an unfinished job.
        assert job_repository.get_job_by_id(job.id) == before
        assert before.run_token == job.run_token
        assert not before.is_finalized

    def test_incomplete_page_set_prevents_finalization(
        self, job_repository, page_repository, make_page_extraction, claimed_job
    ):
        job = claimed_job()
        job_repository.set_total_pages(job.id, job.run_token, 3)
        add_pages(page_repository, make_page_extraction, job.id, [S.SUCCEEDED, S.SUCCEEDED])

        with pytest.raises(ExtractionNotFinalizableError, match="incomplete"):
            job_repository.finalize_run(job.id, job.run_token)

    def test_unknown_page_count_prevents_finalization(
        self, job_repository, claimed_job
    ):
        job = claimed_job()

        with pytest.raises(ExtractionNotFinalizableError):
            job_repository.finalize_run(job.id, job.run_token)

    def test_a_job_that_cannot_be_finalized_can_still_be_completed_and_resumed(
        self, job_repository, page_repository, make_page_extraction, claimed_job
    ):
        job = self.prepared(
            job_repository,
            page_repository,
            make_page_extraction,
            claimed_job,
            [S.SUCCEEDED, S.RETRYABLE_FAILURE],
        )

        with pytest.raises(ExtractionNotFinalizableError):
            job_repository.finalize_run(job.id, job.run_token)

        done = job_repository.complete_run(job.id, job.run_token)
        resumed = job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)

        assert done.status == ExtractionJobStatus.COMPLETED
        assert not done.is_finalized
        assert resumed is not None

    def test_stale_run_cannot_finalize(
        self, job_repository, page_repository, make_page_extraction, new_job
    ):
        job = new_job()
        old = job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)
        job_repository.set_total_pages(job.id, old.run_token, 0)
        job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0 + RUN_TIMEOUT)

        with pytest.raises(StaleRunError):
            job_repository.finalize_run(job.id, old.run_token)

        assert not job_repository.get_job_by_id(job.id).is_finalized


class TestFinalizeAbandoned:

    REASON = "Source is flaky; not worth retrying"

    def open_job_with_pages(
        self, job_repository, page_repository, make_page_extraction, claimed_job, statuses
    ):
        job = claimed_job()
        job_repository.set_total_pages(job.id, job.run_token, len(statuses))
        add_pages(page_repository, make_page_extraction, job.id, statuses)
        return job_repository.complete_run(job.id, job.run_token)

    def test_freezes_retryable_failures_with_a_reason(
        self, job_repository, page_repository, make_page_extraction, claimed_job
    ):
        job = self.open_job_with_pages(
            job_repository,
            page_repository,
            make_page_extraction,
            claimed_job,
            [S.SUCCEEDED, S.RETRYABLE_FAILURE],
        )
        pages_before = page_repository.get_pages_by_job_id(job.id)

        frozen = job_repository.finalize_abandoned(
            job.id,
            RUN_TIMEOUT,
            reason=self.REASON,
            status=ExtractionJobStatus.COMPLETED,
        )

        assert frozen.is_finalized
        assert frozen.finalization_reason == self.REASON
        assert frozen.status == ExtractionJobStatus.COMPLETED

        # Page statuses and error details are preserved exactly.
        pages_after = page_repository.get_pages_by_job_id(job.id)
        assert pages_after == pages_before
        assert pages_after[1].status == S.RETRYABLE_FAILURE
        assert pages_after[1].error_type == "SomeExtractionError"
        assert pages_after[1].error_message == "something went wrong"

    def test_reason_is_trimmed_and_required(
        self, job_repository, new_job
    ):
        job = new_job()

        for bad in ("", "   ", None, 5):
            with pytest.raises(ValueError):
                job_repository.finalize_abandoned(
                    job.id, RUN_TIMEOUT, reason=bad, status=ExtractionJobStatus.FAILED
                )

    def test_status_must_be_completed_or_failed(self, job_repository, new_job):
        job = new_job()

        with pytest.raises(ValueError):
            job_repository.finalize_abandoned(
                job.id,
                RUN_TIMEOUT,
                reason=self.REASON,
                status=ExtractionJobStatus.PROCESSING,
            )

    @pytest.mark.parametrize("status", [S.PENDING, S.PROCESSING])
    def test_unfinished_pages_still_block_manual_finalization(
        self, job_repository, page_repository, make_page_extraction, claimed_job, status
    ):
        job = self.open_job_with_pages(
            job_repository,
            page_repository,
            make_page_extraction,
            claimed_job,
            [S.SUCCEEDED, status],
        )

        with pytest.raises(ExtractionNotFinalizableError):
            job_repository.finalize_abandoned(
                job.id,
                RUN_TIMEOUT,
                reason=self.REASON,
                status=ExtractionJobStatus.COMPLETED,
            )

        assert not job_repository.get_job_by_id(job.id).is_finalized

    def test_cannot_finalize_while_a_run_is_active(
        self, job_repository, claimed_job
    ):
        job = claimed_job()

        with pytest.raises(ExtractionAlreadyRunningError):
            job_repository.finalize_abandoned(
                job.id,
                RUN_TIMEOUT,
                reason=self.REASON,
                status=ExtractionJobStatus.FAILED,
                now=T0 + timedelta(minutes=1),
            )

        current = job_repository.get_job_by_id(job.id)
        assert not current.is_finalized
        assert current.run_token == job.run_token

    def test_an_expired_claim_does_not_block_and_fences_out_its_run(
        self, job_repository, claimed_job
    ):
        job = claimed_job()

        frozen = job_repository.finalize_abandoned(
            job.id,
            RUN_TIMEOUT,
            reason=self.REASON,
            status=ExtractionJobStatus.FAILED,
            now=T0 + RUN_TIMEOUT + timedelta(seconds=1),
        )

        assert frozen.is_finalized
        assert frozen.run_token is None

        with pytest.raises(ExtractionFinalizedError):
            job_repository.complete_run(job.id, job.run_token)

    def test_document_that_never_opened_is_finalized_as_failed(
        self, job_repository, new_job
    ):
        job = new_job()
        job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)
        failed = job_repository.fail_run(
            job.id, job_repository.get_job_by_id(job.id).run_token
        )

        frozen = job_repository.finalize_abandoned(
            failed.id,
            RUN_TIMEOUT,
            reason="Document is corrupt",
            status=ExtractionJobStatus.FAILED,
        )

        assert frozen.status == ExtractionJobStatus.FAILED
        assert frozen.finalization_reason == "Document is corrupt"
        assert frozen.total_pages is None

    def test_a_failed_result_cannot_hide_extracted_pages(
        self, job_repository, page_repository, make_page_extraction, claimed_job
    ):
        job = self.open_job_with_pages(
            job_repository,
            page_repository,
            make_page_extraction,
            claimed_job,
            [S.SUCCEEDED],
        )

        with pytest.raises(ExtractionNotFinalizableError, match="failed result"):
            job_repository.finalize_abandoned(
                job.id,
                RUN_TIMEOUT,
                reason=self.REASON,
                status=ExtractionJobStatus.FAILED,
            )

    def test_finalizing_twice_is_rejected(self, job_repository, new_job):
        job = new_job()
        job_repository.finalize_abandoned(
            job.id, RUN_TIMEOUT, reason=self.REASON, status=ExtractionJobStatus.FAILED
        )

        with pytest.raises(ExtractionFinalizedError):
            job_repository.finalize_abandoned(
                job.id,
                RUN_TIMEOUT,
                reason="again",
                status=ExtractionJobStatus.FAILED,
            )

        assert job_repository.get_job_by_id(job.id).finalization_reason == self.REASON

    def test_unknown_job_is_rejected(self, job_repository):
        with pytest.raises(ExtractionJobNotFoundError):
            job_repository.finalize_abandoned(
                uuid4(),
                RUN_TIMEOUT,
                reason=self.REASON,
                status=ExtractionJobStatus.FAILED,
            )

    def test_frozen_result_allows_the_next_generation(
        self, job_repository, new_job
    ):
        job = new_job()
        job_repository.finalize_abandoned(
            job.id, RUN_TIMEOUT, reason=self.REASON, status=ExtractionJobStatus.FAILED
        )

        assert new_job().generation == 2


class TestConnectionOwnership:

    def test_external_connection_is_not_closed(
        self, extraction_db_path, make_extraction_job
    ):
        repository = ExtractionJobRepository(extraction_db_path)
        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            job = repository.create_next_generation(
                make_extraction_job(), connection=conn
            )

            row = conn.execute(
                "SELECT id FROM extraction_jobs WHERE id = ?", (str(job.id),)
            ).fetchone()
            assert row is not None
        finally:
            conn.close()

    def test_external_transaction_is_not_committed(
        self, extraction_db_path, make_extraction_job
    ):
        repository = ExtractionJobRepository(extraction_db_path)
        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            conn.execute("BEGIN")
            job = repository.create_next_generation(
                make_extraction_job(), connection=conn
            )

            assert conn.in_transaction

            conn.rollback()

            assert repository.get_job_by_id(job.id) is None
        finally:
            conn.close()

    def test_lifecycle_operations_join_the_callers_transaction(
        self, extraction_db_path, make_extraction_job
    ):
        repository = ExtractionJobRepository(extraction_db_path)
        job = repository.create_next_generation(make_extraction_job())

        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            conn.execute("BEGIN")
            claimed = repository.claim_run(job.id, RUN_TIMEOUT, now=T0, connection=conn)
            repository.set_total_pages(job.id, claimed.run_token, 9, connection=conn)

            assert conn.in_transaction
            conn.rollback()

            persisted = repository.get_job_by_id(job.id)
            assert persisted.run_token is None
            assert persisted.total_pages is None
            assert persisted.status == ExtractionJobStatus.PENDING
        finally:
            conn.close()

    def test_failed_operation_leaves_the_supplied_connection_usable(
        self, extraction_db_path, make_extraction_job
    ):
        repository = ExtractionJobRepository(extraction_db_path)
        job = repository.create_next_generation(make_extraction_job())

        conn = sqlite3.connect(extraction_db_path)
        conn.row_factory = sqlite3.Row

        try:
            with pytest.raises(StaleRunError):
                repository.complete_run(job.id, uuid4(), connection=conn)

            # Not closed: it can still be used.
            assert conn.execute("SELECT 1").fetchone()[0] == 1
        finally:
            conn.close()

    def test_repository_owned_transaction_commits(
        self, job_repository, make_extraction_job
    ):
        job = job_repository.create_next_generation(make_extraction_job())

        result = job_repository.get_job_by_id(job.id)

        assert result is not None
        assert result.id == job.id

    def test_repository_owned_transaction_rolls_back_on_error(
        self, job_repository, extraction_db_path
    ):
        with pytest.raises(ExtractionJobNotFoundError):
            job_repository.complete_run(uuid4(), uuid4())

        conn = sqlite3.connect(extraction_db_path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM extraction_jobs").fetchone()[0] == 0
        finally:
            conn.close()


class TestConcurrency:
    """Real threads, each with its own connection, released together."""

    THREADS = 8

    def run_concurrently(self, target, count=None):
        count = count or self.THREADS
        barrier = threading.Barrier(count)
        outcomes = [None] * count

        def runner(index):
            barrier.wait()
            try:
                outcomes[index] = ("ok", target(index))
            except Exception as exc:  # noqa: BLE001 - recorded for assertions
                outcomes[index] = ("error", exc)

        threads = [threading.Thread(target=runner, args=(i,)) for i in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)

        assert all(outcome is not None for outcome in outcomes), "a thread hung"
        return outcomes

    def test_concurrent_first_generation_creates_exactly_one_job(
        self, extraction_db_path, make_extraction_job
    ):
        def attempt(index):
            repository = ExtractionJobRepository(extraction_db_path)
            return repository.create_next_generation(make_extraction_job())

        outcomes = self.run_concurrently(attempt)

        successes = [value for kind, value in outcomes if kind == "ok"]
        errors = [value for kind, value in outcomes if kind == "error"]

        assert len(successes) == 1
        assert successes[0].generation == 1
        assert len(errors) == self.THREADS - 1
        assert all(isinstance(error, UnfinishedGenerationError) for error in errors)

        conn = sqlite3.connect(extraction_db_path)
        try:
            assert conn.execute("SELECT COUNT(*) FROM extraction_jobs").fetchone()[0] == 1
        finally:
            conn.close()

    def test_concurrent_next_generation_never_conflicts(
        self,
        extraction_db_path,
        job_repository,
        page_repository,
        make_page_extraction,
        make_extraction_job,
        new_job,
    ):
        finalized_generation(
            job_repository, page_repository, make_page_extraction, new_job
        )

        def attempt(index):
            repository = ExtractionJobRepository(extraction_db_path)
            return repository.create_next_generation(make_extraction_job())

        outcomes = self.run_concurrently(attempt)

        successes = [value for kind, value in outcomes if kind == "ok"]
        errors = [value for kind, value in outcomes if kind == "error"]

        assert [job.generation for job in successes] == [2]
        assert all(isinstance(error, UnfinishedGenerationError) for error in errors)

        conn = sqlite3.connect(extraction_db_path)
        try:
            rows = conn.execute(
                "SELECT generation, finalized_at IS NULL FROM extraction_jobs "
                "ORDER BY generation"
            ).fetchall()
        finally:
            conn.close()

        assert rows == [(1, 0), (2, 1)]

    def test_concurrent_claims_have_exactly_one_owner(
        self, extraction_db_path, new_job
    ):
        job = new_job()

        def attempt(index):
            repository = ExtractionJobRepository(extraction_db_path)
            return repository.claim_run(job.id, RUN_TIMEOUT)

        outcomes = self.run_concurrently(attempt)

        assert all(kind == "ok" for kind, _ in outcomes)
        claims = [value for _, value in outcomes if value is not None]

        assert len(claims) == 1
        persisted = ExtractionJobRepository(extraction_db_path).get_job_by_id(job.id)
        assert persisted.run_token == claims[0].run_token

    def test_concurrent_reclaims_of_an_expired_claim_have_one_winner(
        self, extraction_db_path, job_repository, new_job
    ):
        job = new_job()
        job_repository.claim_run(job.id, RUN_TIMEOUT, now=T0)
        later = T0 + RUN_TIMEOUT + timedelta(minutes=1)

        def attempt(index):
            repository = ExtractionJobRepository(extraction_db_path)
            return repository.claim_run(job.id, RUN_TIMEOUT, now=later)

        outcomes = self.run_concurrently(attempt)

        winners = [value for _, value in outcomes if value is not None]
        assert len(winners) == 1

    def test_finalization_and_page_update_cannot_interleave_inconsistently(
        self, extraction_db_path, make_extraction_job, make_page_extraction
    ):
        """
        A page finishing while the job is being finalized: finalization either
        sees the finished page and freezes, or sees the page still processing
        and is refused. It can never freeze a job around an unsettled page.
        """
        for _ in range(15):
            job_repository = ExtractionJobRepository(extraction_db_path)
            page_repository = PageExtractionRepository(extraction_db_path)

            template = make_extraction_job(extractor_version=f"race-{uuid4()}")
            job = job_repository.create_next_generation(template)
            claimed = job_repository.claim_run(job.id, RUN_TIMEOUT)
            token = claimed.run_token
            job_repository.set_total_pages(job.id, token, 1)
            page_repository.initialize_pages(job.id, token, 1)
            page = page_repository.get_page_by_number(job.id, 1)
            page_repository.claim_page_for_processing(
                page.id, timedelta(minutes=5), token
            )
            processing = page_repository.get_page_by_number(job.id, 1)

            result_page = replace(
                processing,
                status=S.SUCCEEDED,
                text="done",
                method="m",
                processing_started_at=None,
            )

            def attempt(index):
                if index == 0:
                    return PageExtractionRepository(extraction_db_path).save_page_result(
                        result_page, token
                    )
                return ExtractionJobRepository(extraction_db_path).finalize_run(
                    job.id, token
                )

            outcomes = self.run_concurrently(attempt, count=2)
            save_outcome, finalize_outcome = outcomes

            # The page result always lands: finalization cannot win first.
            assert save_outcome == ("ok", True)

            persisted_page = page_repository.get_page_by_number(job.id, 1)
            persisted_job = job_repository.get_job_by_id(job.id)
            assert persisted_page.status == S.SUCCEEDED

            if finalize_outcome[0] == "ok":
                assert persisted_job.is_finalized
            else:
                assert isinstance(finalize_outcome[1], ExtractionNotFinalizableError)
                assert not persisted_job.is_finalized
                # Retrying now that the page has settled succeeds.
                assert job_repository.finalize_run(job.id, token).is_finalized
