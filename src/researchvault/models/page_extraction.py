from dataclasses import dataclass, field
from datetime import datetime, timezone
import uuid

from researchvault.models.extraction_enums import PageExtractionStatus
from researchvault.models.extraction_job import is_valid_datetime, utc_now


_FAILURE_STATUSES = {
    PageExtractionStatus.RETRYABLE_FAILURE,
    PageExtractionStatus.PERMANENT_FAILURE,
}


#this class is for each individual page that is being extracted
@dataclass
class PageExtraction:
    job_id: uuid.UUID       #the main job extraction that it belongs to 
    page_number: int
    id: uuid.UUID = field(default_factory=uuid.uuid4)
    status: PageExtractionStatus = PageExtractionStatus.PENDING
    text: str | None = None
    method: str | None = None       #Extraction method used
    error_type: str | None = None
    error_message: str | None = None
    attempt_count: int = 0
    processing_started_at: datetime | None = None
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    

    def __post_init__(self) -> None:
        if not isinstance(self.id, uuid.UUID):
            raise ValueError("Invalid page extraction id type")

        if not isinstance(self.job_id, uuid.UUID):
            raise ValueError("Invalid extraction job id type")

        if isinstance(self.page_number, bool) or not isinstance(self.page_number, int):
            raise ValueError("Page number must be an integer")
        if self.page_number < 1:
            raise ValueError("Page number must be greater than or equal to 1")

        if not isinstance(self.status, PageExtractionStatus):
            raise ValueError("Invalid page extraction status")

        if self.text is not None and not isinstance(self.text, str):
            raise ValueError("Extracted text must be a string or None")

        if self.method is not None:
            if not isinstance(self.method, str) or not self.method.strip():
                raise ValueError("Extraction method must be a non-empty string or None")

        if isinstance(self.attempt_count, bool) or not isinstance(self.attempt_count, int):
            raise ValueError("Attempt count must be an integer")
        if self.attempt_count < 0:
            raise ValueError("Attempt count cannot be negative")

        for field_name in ("created_at", "updated_at"):
            value = getattr(self, field_name)
            if not is_valid_datetime(value):
                raise ValueError(
                    f"Naive {field_name} datetime is not allowed; must be timezone-aware."
                )
            setattr(self, field_name, value.astimezone(timezone.utc))

        if self.status in _FAILURE_STATUSES:
            if not isinstance(self.error_type, str) or not self.error_type.strip():
                raise ValueError("Failure status requires a non-empty error type")
            if not isinstance(self.error_message, str) or not self.error_message.strip():
                raise ValueError("Failure status requires a non-empty error message")
        elif self.error_type is not None or self.error_message is not None:
            raise ValueError("Error details are only allowed for failure statuses")
        
        if self.processing_started_at is not None:
            if not is_valid_datetime(self.processing_started_at):
                raise ValueError(
                    "processing_started_at must be a timezone-aware datetime"
                )

            self.processing_started_at = self.processing_started_at.astimezone(
                timezone.utc
            )

        if self.status == PageExtractionStatus.PROCESSING:
            if self.processing_started_at is None:
                raise ValueError(
                    "processing_started_at is required when status is processing"
                )
        elif self.processing_started_at is not None:
            raise ValueError(
                "processing_started_at must be None when page is not processing"
            )
