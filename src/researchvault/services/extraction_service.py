from contextlib import ExitStack
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Sequence
import uuid

from researchvault.database.connection import connection_scope
from researchvault.extraction.extractors.base import DocumentExtractor
from researchvault.extraction.worker import ExtractionWorker, WorkerResult
from researchvault.models.extraction_enums import (
    ExtractionJobStatus,
    ExtractionOutcome,
    PageExtractionStatus,
)
from researchvault.models.extraction_job import ExtractionJob, utc_now
from researchvault.models.page_extraction import PageExtraction
from researchvault.repositories.extraction_job_repository import ExtractionJobRepository
from researchvault.repositories.page_extraction_repository import PageExtractionRepository


@dataclass(frozen=True)
class ExtractionServiceResult:
    job: ExtractionJob
    outcome: ExtractionOutcome
    worker_result: WorkerResult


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

    Running a job that already exists (same content, extractor, version and
    configuration) resumes it: finished pages are skipped by the worker and
    pages with retryable failures are attempted again. COMPLETED therefore
    means "one worker pass finished", not "every page succeeded"; the
    derived outcome carries that distinction.

    Known limitation: nothing prevents two concurrent runs of the same job.
    Page claiming keeps page processing safe, but one run may mark the job
    COMPLETED while the other is still working.
    """

    def __init__(
        self,
        job_repository: ExtractionJobRepository,
        page_repository: PageExtractionRepository,
        worker: ExtractionWorker,
    ) -> None:
        self.job_repository = job_repository
        self.page_repository = page_repository
        self.worker = worker

    def run_extraction(
        self,
        content_id: uuid.UUID,
        document_path: str | Path, #actual physical storage path (CAS)
        extractor: DocumentExtractor, 
        config_json: str = "{}",
    ) -> ExtractionServiceResult:
        if isinstance(document_path, str):
            document_path = Path(document_path)
        elif not isinstance(document_path, Path):
            raise TypeError("document_path must be a str or Path")

        if not callable(getattr(extractor, "open_document", None)):
            raise TypeError("extractor must provide an open_document() method")

        # Constructing the model validates the content id, extractor identity
        # and configuration before anything is written.
        job = self.job_repository.create_or_get(
            ExtractionJob(
                content_id=content_id,
                extractor_name=extractor.name,
                extractor_version=extractor.version,
                config_json=config_json,
            )
        )

        with ExitStack() as stack:
            # Only failures to open the document are job failures. Errors
            # raised later propagate with the job left as it is.
            try:
                document = stack.enter_context(extractor.open_document(document_path))
            except Exception:
                self._persist_job(
                    replace(job, status=ExtractionJobStatus.FAILED, updated_at=utc_now())
                )
                raise

            page_count = document.page_count

            job = self._persist_job(
                replace(
                    job,
                    status=ExtractionJobStatus.PROCESSING,
                    total_pages=page_count,
                    updated_at=utc_now(),
                )
            )

            self._initialize_pages(job.id, page_count)

            worker_result = self.worker.process_pages(job.id, document)

        # The document is closed by now. If closing had failed, the job would
        # still be PROCESSING rather than COMPLETED.
        job = self._persist_job(
            replace(job, status=ExtractionJobStatus.COMPLETED, updated_at=utc_now())
        )

        pages = self.page_repository.get_pages_by_job_id(job.id)

        return ExtractionServiceResult(
            job=job,
            outcome=derive_outcome(job.status, pages),
            worker_result=worker_result,
        )

    def _initialize_pages(self, job_id: uuid.UUID, page_count: int) -> None:
        """
        Create missing page records for pages 1..page_count.

        Existing records are never modified, so this is safe to repeat. All
        records are created in one short transaction that is finished before
        any extraction starts.
        """
        with connection_scope(self.page_repository.db_path) as connection:
            for page_number in range(1, page_count + 1):
                self.page_repository.create_or_get(
                    PageExtraction(job_id=job_id, page_number=page_number),
                    connection=connection,
                )

    def _persist_job(self, job: ExtractionJob) -> ExtractionJob:
        if not self.job_repository.update_job(job):
            raise RuntimeError(f"Could not persist extraction job {job.id}.")

        return job
