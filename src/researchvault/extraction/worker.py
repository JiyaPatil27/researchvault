from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import uuid

from researchvault.extraction.exceptions import PermanentExtractionError, RetryableExtractionError
from researchvault.extraction.extractors.base import OpenedDocument
from researchvault.models.extraction_enums import PageExtractionStatus
from researchvault.models.page_extraction import PageExtraction
from researchvault.repositories.page_extraction_repository import PageExtractionRepository


@dataclass(frozen=True)
class WorkerResult:
    processed_pages: int
    succeeded_pages: int
    retryable_failures: int
    permanent_failures: int
    skipped_pages: int

class ExtractionWorker :

    def __init__(self, page_repository : PageExtractionRepository, recovery_timeout: timedelta,) -> None:
        if not isinstance(recovery_timeout, timedelta):
            raise TypeError("recovery_timeout must be a timedelta")

        if recovery_timeout <= timedelta(0):
            raise ValueError("recovery_timeout must be positive")

        self.page_repository = page_repository
        self.recovery_timeout = recovery_timeout


    def process_pages(
        self,
        job_id : uuid.UUID,
        document: OpenedDocument,
        run_token : uuid.UUID,
    ) -> WorkerResult:
        """
        Process all eligible pages belonging to an extraction job.

        `run_token` is the fencing token of the run that owns the job. Every
        page claim and every persisted result is checked against it, so a
        worker whose claim expired and was taken over by another run cannot
        write anything: it fails with StaleRunError at its next page.

        Page-level failures are recorded and do not stop the job.
        Unexpected exceptions (including StaleRunError) are allowed to
        propagate.

        """
        if not isinstance(job_id, uuid.UUID):
            raise TypeError("job_id must be a UUID")

        if not isinstance(run_token, uuid.UUID):
            raise TypeError("run_token must be a UUID")

        pages = self.page_repository.get_pages_by_job_id(job_id)

        expected_page_numbers = list(
            range(1, document.page_count + 1)
        )
        actual_page_numbers = [
            page.page_number for page in pages
        ]

        if actual_page_numbers != expected_page_numbers:
            raise ValueError(
                "Page records do not match the opened document's page count."
        )
        processed_pages = 0
        succeeded_pages = 0
        retryable_failures = 0
        permanent_failures = 0
        skipped_pages = 0

        for page in pages :
            #We must build the final result from this claimed record, not the stale record fetched before claiming.
            claimed_page = (
                self.page_repository.claim_page_for_processing(
                    page_id=page.id,
                    recovery_timeout=self.recovery_timeout,
                    run_token=run_token,
                )
            )
            if claimed_page is None :
                skipped_pages+=1
                continue

            processed_pages += 1

            try : 
                extracted_content = document.extract_page(
                    claimed_page.page_number
                )
            #When you call replace(), Python essentially does the following:
                # 1. Takes all the existing field values from claimed_page.
                # 2. Copies them into a new Page instance.
                # 3. Overrides the fields you explicitly supplied.
                # 4. Returns the newly created instance.
                # 5.Fields you don't explicitly provide to replace() retain their original values.
            except RetryableExtractionError as exc:
                failed_page = replace(
                    claimed_page, #the instance who's values are to be replaced 
                    status=PageExtractionStatus.RETRYABLE_FAILURE,
                    text=None,
                    method=None,
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                    processing_started_at=None,
                    updated_at=datetime.now(timezone.utc),
                )

                self._persist_page(failed_page, run_token)
                retryable_failures += 1

            except PermanentExtractionError as exc:
                failed_page = replace(
                    claimed_page,
                    status=PageExtractionStatus.PERMANENT_FAILURE,
                    text=None,
                    method=None,
                    error_type=type(exc).__name__,
                    error_message=str(exc),
                    processing_started_at=None,
                    updated_at=datetime.now(timezone.utc),
                )

                self._persist_page(failed_page, run_token)
                permanent_failures += 1

            else:
                successful_page = replace(
                    claimed_page,
                    status=PageExtractionStatus.SUCCEEDED,
                    text=extracted_content.text,
                    method=extracted_content.method,
                    error_type=None,
                    error_message=None,
                    processing_started_at=None,
                    updated_at=datetime.now(timezone.utc),
                )

                self._persist_page(successful_page, run_token)
                succeeded_pages += 1
        
        return WorkerResult(
            processed_pages=processed_pages,
            succeeded_pages=succeeded_pages,
            retryable_failures=retryable_failures,
            permanent_failures=permanent_failures,
            skipped_pages=skipped_pages,
        )
        
    def _persist_page(self, page : PageExtraction, run_token : uuid.UUID) -> None:
        updated = self.page_repository.save_page_result(page, run_token)

        if not updated:
            raise RuntimeError(
                f"Could not persist extraction result for page "
                f"{page.page_number}."
            )






