from datetime import datetime, timedelta, timezone
import uuid

import pytest

from researchvault.models.extraction_enums import PageExtractionStatus
from researchvault.models.page_extraction import PageExtraction


JOB_ID = uuid.uuid4()
TIME = datetime.fromisoformat("2026-11-29T01:13:00+05:30")


def make_page(**overrides):
    values = {"job_id": JOB_ID, "page_number": 1}
    values.update(overrides)
    return PageExtraction(**values)


def test_valid_page_extraction_created_with_defaults():
    page = make_page()
    assert isinstance(page.id, uuid.UUID)
    assert page.job_id == JOB_ID
    assert page.page_number == 1
    assert page.status == PageExtractionStatus.PENDING
    assert page.text is None
    assert page.method is None
    assert page.error_type is None
    assert page.error_message is None
    assert page.attempt_count == 0


def test_successful_page_can_contain_empty_text():
    page = make_page(status=PageExtractionStatus.SUCCEEDED, text="")
    assert page.status == PageExtractionStatus.SUCCEEDED
    assert page.text == ""


def test_successful_page_can_have_text_and_method():
    page = make_page(
        status=PageExtractionStatus.SUCCEEDED,
        text="Extracted content",
        method="native_text",
        attempt_count=1,
    )
    assert page.text == "Extracted content"
    assert page.method == "native_text"
    assert page.attempt_count == 1


@pytest.mark.parametrize("status", [
    PageExtractionStatus.RETRYABLE_FAILURE,
    PageExtractionStatus.PERMANENT_FAILURE,
])
def test_failure_status_requires_error_details(status):
    with pytest.raises(ValueError):
        make_page(status=status)


@pytest.mark.parametrize("status", [
    PageExtractionStatus.RETRYABLE_FAILURE,
    PageExtractionStatus.PERMANENT_FAILURE,
])
def test_failure_status_accepts_error_details(status):
    page = make_page(
        status=status,
        error_type="ResourceAllocationError",
        error_message="Not enough memory",
    )
    assert page.error_type == "ResourceAllocationError"
    assert page.error_message == "Not enough memory"


@pytest.mark.parametrize("field,value", [
    ("id", "not-a-uuid"),
    ("job_id", "not-a-uuid"),
    ("page_number", 0),
    ("page_number", -1),
    ("page_number", 1.5),
    ("page_number", True),
    ("status", "pending"),
    ("text", 123),
    ("method", ""),
    ("method", "   "),
    ("method", 123),
    ("attempt_count", -1),
    ("attempt_count", 1.5),
    ("attempt_count", True),
])
def test_invalid_page_values_rejected(field, value):
    with pytest.raises(ValueError):
        make_page(**{field: value})


@pytest.mark.parametrize("field,value", [
    ("error_type", "SomeError"),
    ("error_message", "Something failed"),
])
def test_error_details_rejected_for_non_failure_status(field, value):
    with pytest.raises(ValueError):
        make_page(**{field: value})


@pytest.mark.parametrize("field,value", [
    ("error_type", ""),
    ("error_type", "   "),
    ("error_type", 123),
    ("error_message", ""),
    ("error_message", "   "),
    ("error_message", 123),
])
def test_invalid_failure_details_rejected(field, value):
    with pytest.raises(ValueError):
        values = {
            "status": PageExtractionStatus.RETRYABLE_FAILURE,
            "error_type": "SomeError",
            "error_message": "Failure",
        }
        values[field] = value
        make_page(**values)


@pytest.mark.parametrize("field,value", [
    ("created_at", datetime(2026, 11, 29, 10, 30)),
    ("updated_at", datetime(2026, 11, 29, 10, 30)),
    ("created_at", "2026-11-29"),
    ("updated_at", "2026-11-29"),
])
def test_invalid_datetime_rejected(field, value):
    with pytest.raises(ValueError):
        make_page(**{field: value})


def test_timezone_normalized_to_utc():
    page = make_page(created_at=TIME, updated_at=TIME)
    expected = TIME.astimezone(timezone.utc)
    assert page.created_at == expected
    assert page.updated_at == expected
    assert page.created_at.tzinfo == timezone.utc
    assert page.updated_at.utcoffset() == timedelta(0)


def test_needs_ocr_is_not_a_failure_status():
    page = make_page(status=PageExtractionStatus.NEEDS_OCR)
    assert page.status == PageExtractionStatus.NEEDS_OCR
    assert page.error_type is None
    assert page.error_message is None
