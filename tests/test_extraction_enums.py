from researchvault.models.extraction_enums import (
    ExtractionJobStatus,
    ExtractionOutcome,
    PageExtractionStatus,
)


def test_extraction_job_status_values():
    assert {status.value for status in ExtractionJobStatus} == {
        "pending", "processing", "completed", "failed"
    }


def test_page_extraction_status_values():
    assert {status.value for status in PageExtractionStatus} == {
        "pending",
        "processing",
        "succeeded",
        "retryable_failure",
        "permanent_failure",
        "needs_ocr",
    }


def test_extraction_outcome_values():
    assert {outcome.value for outcome in ExtractionOutcome} == {
        "success", "partial_success", "no_usable_text", "failed"
    }
