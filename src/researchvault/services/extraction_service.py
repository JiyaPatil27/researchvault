from contextlib import ExitStack
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Sequence
import uuid

from researchvault.extraction.exceptions import (
    ExtractionAlreadyRunningError,
    ExtractionJobNotFoundError,
    ExtractionNotFinalizableError,
    UnfinishedGenerationError,
)
from researchvault.extraction.extractors.base import DocumentExtractor
from researchvault.extraction.worker import ExtractionWorker, WorkerResult
from researchvault.models.extraction_enums import (
    ExtractionJobStatus,
    ExtractionOutcome,
    PageExtractionStatus,
)
from researchvault.models.extraction_job import ExtractionJob
from researchvault.models.page_extraction import PageExtraction
from researchvault.repositories.extraction_job_repository import ExtractionJobRepository
from researchvault.repositories.page_extraction_repository import PageExtractionRepository


@dataclass(frozen=True)
class ExtractionServiceResult:
    """
    job:           the persisted generation this result describes.
    outcome:       derived from the job status and its persisted pages.
    worker_result: the counters of the processing pass that just ran, or None
                   when no pass ran (an already finalized result was returned,
                   or a generation was finalized without processing).
    """

    job: ExtractionJob
    outcome: ExtractionOutcome
    worker_result: WorkerResult | None


def _has_usable_text(page: PageExtraction) -> bool:
    return (
        page.status == PageExtractionStatus.SUCCEEDED
        and page.text is not None
        and bool(page.text.strip())
    )


def derive_outcome(
    job_status: ExtractionJobStatus,
    pages: Sequence[PageExtraction],
) -> ExtractionOutcome:
    """
    Derive the aggregate outcome from the job status and persisted pages.

    A document with no pages has no usable text, so it is NO_USABLE_TEXT
    rather than a vacuous SUCCESS.
    """
    if job_status == ExtractionJobStatus.FAILED:
        return ExtractionOutcome.FAILED

    usable_pages = sum(1 for page in pages if _has_usable_text(page))

    if usable_pages == 0:
        return ExtractionOutcome.NO_USABLE_TEXT

    if usable_pages == len(pages):
        return ExtractionOutcome.SUCCESS

    return ExtractionOutcome.PARTIAL_SUCCESS


class ExtractionService:
    """
    Coordinates the job-level lifecycle of an extraction.

    The service owns job state transitions; the worker owns page-level
    processing and page state transitions.

    An extraction identity (content, extractor, version, configuration) has
    numbered generations:

    * The first call creates generation 1.
    * A later call resumes the unfinished generation, if there is one: pages
      that finished are skipped and retryable failures are attempted again.
    * If the latest generation is finalized, a later call returns that frozen
      result without opening or reprocessing the document.
    * ``new_generation=True`` creates the next generation, but only when the
      previous one is finalized.

    Status and finalization are separate. COMPLETED means one processing pass
    finished; whether the result is frozen is decided by ``finalized_at``. A
    pass is finalized automatically only when every page is terminal
    (succeeded, permanent failure, needs OCR). Otherwise the generation stays
    open for the next run. ``finalize_extraction`` freezes a result on purpose,
    e.g. to give up on retryable failures.

    Only one run can own a generation at a time. A run claims the job with a
    token before opening the document, and every job and page write checks that
    token, so a run whose claim expired (``run_timeout``) and was taken over
    cannot overwrite the new run's work; it fails with StaleRunError.
    ``run_timeout`` must exceed the longest healthy run, and should be at least
    the worker's ``recovery_timeout``: pages a crashed run left PROCESSING are
    only retried once that timeout has also elapsed.
    """

    def __init__(
        self,
        job_repository: ExtractionJobRepository,
        page_repository: PageExtractionRepository,
        worker: ExtractionWorker,
        run_timeout: timedelta,
    ) -> None:
        if not isinstance(run_timeout, timedelta):
            raise TypeError("run_timeout must be a timedelta")

        if run_timeout <= timedelta(0):
            raise ValueError("run_timeout must be positive")

        self.job_repository = job_repository
        self.page_repository = page_repository
        self.worker = worker
        self.run_timeout = run_timeout

    def run_extraction(
        self,
        content_id: uuid.UUID,
        document_path: str | Path, #actual physical storage path (CAS)
        extractor: DocumentExtractor, 
        config_json: str = "{}",
        *,
        new_generation: bool = False,
    ) -> ExtractionServiceResult:
        """
        Run, resume or reuse an extraction.

        Raises UnfinishedGenerationError if ``new_generation`` is requested
        while the previous generation is unfinished, and
        ExtractionAlreadyRunningError if another run currently owns the
        generation.
        """
        document_path = self._validate_path(document_path)
        template = self._build_job(content_id, extractor, config_json)

        job = self._select_generation(template, new_generation)

        if job.is_finalized:
            return self._result(job, worker_result=None)

        claimed = self.job_repository.claim_run(job.id, self.run_timeout)

        if claimed is None:
            current = self.job_repository.get_job_by_id(job.id)

            if current is not None and current.is_finalized:
                # Finalized by another run between our lookup and our claim.
                return self._result(current, worker_result=None)

            raise ExtractionAlreadyRunningError(
                f"Extraction job {job.id} is being processed by another run."
            )

        job = claimed
        run_token = job.run_token

        with ExitStack() as stack:
            # Only failures to open the document fail the attempt. Errors
            # raised later propagate and leave the claim to expire, so the job
            # is recovered by the normal timeout.
            try:
                document = stack.enter_context(extractor.open_document(document_path))
            except Exception:
                self.job_repository.fail_run(job.id, run_token)
                raise

            page_count = document.page_count

            job = self.job_repository.set_total_pages(job.id, run_token, page_count)

            self.page_repository.initialize_pages(job.id, run_token, page_count)

            worker_result = self.worker.process_pages(job.id, document, run_token)

        # The document is closed by now. If closing had failed, the claim would
        # still be held and nothing below would have happened.
        try:
            job = self.job_repository.finalize_run(job.id, run_token)
        except ExtractionNotFinalizableError:
            # Retryable failures (or pages another run still holds): keep the
            # generation open so the next run resumes it.
            job = self.job_repository.complete_run(job.id, run_token)

        return self._result(job, worker_result)

    def finalize_extraction(
        self,
        content_id: uuid.UUID,
        extractor: DocumentExtractor,
        config_json: str = "{}",
        *,
        reason: str,
    ) -> ExtractionServiceResult:
        """
        Freeze the unfinished generation of an extraction on purpose.

        Use this when the caller decides not to retry what is left, e.g.
        retryable failures, or a document that cannot be opened. Page statuses
        and error details are kept exactly as they are and the reason is
        recorded. A generation whose document was never opened is finalized as
        FAILED.

        Raises ExtractionAlreadyRunningError while a run owns the generation,
        and ExtractionNotFinalizableError while any page is pending or
        processing: a result is never frozen over unfinished work.
        """
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A finalization reason is required")

        template = self._build_job(content_id, extractor, config_json)

        job = self.job_repository.get_unfinished_job(
            template.content_id,
            template.extractor_name,
            template.extractor_version,
            template.config_hash,
        )

        if job is None:
            raise ExtractionJobNotFoundError(
                "There is no unfinished extraction to finalize."
            )

        status = (
            ExtractionJobStatus.FAILED
            if job.total_pages is None
            else ExtractionJobStatus.COMPLETED
        )

        job = self.job_repository.finalize_abandoned(
            job.id,
            self.run_timeout,
            reason=reason,
            status=status,
        )

        return self._result(job, worker_result=None)

    def _select_generation(
        self,
        template: ExtractionJob,
        new_generation: bool,
    ) -> ExtractionJob:
        """
        Find the generation to work on, creating it if needed.

        The checks here only choose a path; the guarantees (one unfinished
        generation, no conflicting numbers) are enforced by the database, so
        a concurrent caller that wins a race is handled by looking again.
        """
        identity = (
            template.content_id,
            template.extractor_name,
            template.extractor_version,
            template.config_hash,
        )

        attempts = 1 if new_generation else 2

        for attempt in range(attempts):
            latest = self.job_repository.get_latest_job(*identity)

            try:
                if latest is None:
                    return self.job_repository.create_next_generation(template)

                if not latest.is_finalized:
                    if new_generation:
                        raise UnfinishedGenerationError(
                            "Generation "
                            f"{latest.generation} of this extraction is not "
                            "finalized; resume or finalize it before starting "
                            "a new generation."
                        )
                    return latest

                if new_generation:
                    return self.job_repository.create_next_generation(template)

                return latest
            except UnfinishedGenerationError:
                if new_generation or attempt == attempts - 1:
                    raise
                # Another caller created the generation first; use theirs.

        raise AssertionError("unreachable")  # pragma: no cover

    def _result(
        self,
        job: ExtractionJob,
        worker_result: WorkerResult | None,
    ) -> ExtractionServiceResult:
        pages = self.page_repository.get_pages_by_job_id(job.id)

        return ExtractionServiceResult(
            job=job,
            outcome=derive_outcome(job.status, pages),
            worker_result=worker_result,
        )

    @staticmethod
    def _validate_path(document_path: str | Path) -> Path:
        if isinstance(document_path, str):
            return Path(document_path)

        if not isinstance(document_path, Path):
            raise TypeError("document_path must be a str or Path")

        return document_path

    @staticmethod
    def _build_job(
        content_id: uuid.UUID,
        extractor: DocumentExtractor,
        config_json: str,
    ) -> ExtractionJob:
        if not callable(getattr(extractor, "open_document", None)):
            raise TypeError("extractor must provide an open_document() method")

        # Constructing the model validates the content id, extractor identity
        # and configuration before anything is written.
        return ExtractionJob(
            content_id=content_id,
            extractor_name=extractor.name,
            extractor_version=extractor.version,
            config_json=config_json,
        )
