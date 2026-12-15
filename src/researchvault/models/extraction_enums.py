from enum import StrEnum

#overall status of a particular content version and configuration. 
class ExtractionJobStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


#status of individual pages of an extractio job (pdf)
class PageExtractionStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCEEDED = "succeeded"
    RETRYABLE_FAILURE = "retryable_failure"
    PERMANENT_FAILURE = "permanent_failure"
    NEEDS_OCR = "needs_ocr"


#aggregate result : combination of results of individual pages.
class ExtractionOutcome(StrEnum):
    """Derived aggregate outcome; this is not persisted as a separate record."""

    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    NO_USABLE_TEXT = "no_usable_text"
    FAILED = "failed"
