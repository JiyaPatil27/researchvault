"""Helpers for repository-level extraction lifecycle tests."""

from datetime import datetime, timedelta, timezone

from researchvault.models.extraction_enums import PageExtractionStatus

RUN_TIMEOUT = timedelta(minutes=30)
T0 = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def page_overrides(status):
    """Field values that make a PageExtraction of `status` valid."""
    if status in (
        PageExtractionStatus.RETRYABLE_FAILURE,
        PageExtractionStatus.PERMANENT_FAILURE,
    ):
        return {
            "error_type": "SomeExtractionError",
            "error_message": "something went wrong",
            "attempt_count": 1,
        }

    if status == PageExtractionStatus.SUCCEEDED:
        return {"text": "page text", "method": "fake_extractor", "attempt_count": 1}

    if status == PageExtractionStatus.PROCESSING:
        return {"attempt_count": 1}

    if status == PageExtractionStatus.NEEDS_OCR:
        return {"attempt_count": 1}

    return {}


def add_pages(page_repository, make_page_extraction, job_id, statuses):
    """Create one page per status (numbered from 1); returns the pages."""
    return [
        page_repository.create_or_get(
            make_page_extraction(
                job_id=job_id,
                page_number=number,
                status=status,
                **page_overrides(status),
            )
        )
        for number, status in enumerate(statuses, start=1)
    ]
