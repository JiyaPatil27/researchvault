from datetime import datetime, timedelta, timezone
import hashlib
import json
import uuid

import pytest

from researchvault.models.extraction_enums import ExtractionJobStatus
from researchvault.models.extraction_job import (
    ExtractionJob,
    normalize_extraction_config,
)


CONTENT_ID = uuid.uuid4()
TIME = datetime.fromisoformat("2026-11-29T01:13:00+05:30")


def make_job(**overrides):
    values = {
        "content_id": CONTENT_ID,
        "extractor_name": "pymupdf",
        "extractor_version": "1.0.0",
    }
    values.update(overrides)
    return ExtractionJob(**values)


def test_valid_job_created_with_defaults():
    job = make_job()
    assert isinstance(job.id, uuid.UUID)
    assert job.content_id == CONTENT_ID
    assert job.status == ExtractionJobStatus.PENDING
    assert job.total_pages is None
    assert job.config_json == "{}"
    assert job.config_hash == hashlib.sha256(b"{}").hexdigest()


def test_config_hash_is_deterministic():
    json_a, hash_a = normalize_extraction_config({"layout": False, "mode": "text"})
    json_b, hash_b = normalize_extraction_config({"mode": "text", "layout": False})
    assert json_a == json_b
    assert hash_a == hash_b


def test_job_uses_normalized_config_and_hash():
    config_json, expected_hash = normalize_extraction_config(
        {"layout": False, "mode": "text"}
    )
    job = make_job(config_json=config_json)
    assert job.config_json == config_json
    assert job.config_hash == expected_hash


@pytest.mark.parametrize("field,value", [
    ("id", "not-a-uuid"),
    ("content_id", "not-a-uuid"),
    ("extractor_name", ""),
    ("extractor_name", "   "),
    ("extractor_name", 123),
    ("extractor_version", ""),
    ("extractor_version", "   "),
    ("extractor_version", 123),
    ("status", "pending"),
    ("total_pages", -1),
    ("total_pages", 1.5),
    ("total_pages", True),
    ("config_json", "{invalid"),
    ("config_json", "[]"),
    ("config_json", '{"b": 2, "a": 1}'),
    ("config_json", 123),
])
def test_invalid_job_values_rejected(field, value):
    with pytest.raises(ValueError):
        make_job(**{field: value})


@pytest.mark.parametrize("value", [0, 1, 100])
def test_valid_total_pages(value):
    assert make_job(total_pages=value).total_pages == value


def test_timezone_normalized_to_utc():
    job = make_job(created_at=TIME, updated_at=TIME)
    expected = TIME.astimezone(timezone.utc)
    assert job.created_at == expected
    assert job.updated_at == expected
    assert job.created_at.tzinfo == timezone.utc
    assert job.created_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize("field,value", [
    ("created_at", datetime(2026, 11, 29, 10, 30)),
    ("updated_at", datetime(2026, 11, 29, 10, 30)),
    ("created_at", "2026-11-29"),
    ("updated_at", "2026-11-29"),
])
def test_invalid_datetime_rejected(field, value):
    with pytest.raises(ValueError):
        make_job(**{field: value})


def test_non_json_config_values_rejected_by_normalizer():
    with pytest.raises(ValueError):
        normalize_extraction_config({"unsupported": object()})


def test_non_mapping_config_rejected_by_normalizer():
    with pytest.raises(ValueError):
        normalize_extraction_config(["not", "a", "mapping"])


# ---------------------------------------------------------
# Generation, run ownership and finalization
# ---------------------------------------------------------

def test_new_job_defaults_to_generation_one_and_is_unfinalized():
    job = make_job()

    assert job.generation == 1
    assert job.run_token is None
    assert job.run_claimed_at is None
    assert job.finalized_at is None
    assert job.finalization_reason is None
    assert job.is_finalized is False


@pytest.mark.parametrize("value", [1, 2, 50])
def test_valid_generation(value):
    assert make_job(generation=value).generation == value


@pytest.mark.parametrize("value", [0, -1, 1.0, "1", True, None])
def test_invalid_generation_rejected(value):
    with pytest.raises(ValueError):
        make_job(generation=value)


def test_run_token_and_claim_time_must_be_set_together():
    with pytest.raises(ValueError, match="set together"):
        make_job(run_token=uuid.uuid4())

    with pytest.raises(ValueError, match="set together"):
        make_job(run_claimed_at=TIME)


def test_run_token_must_be_a_uuid():
    with pytest.raises(ValueError, match="run token"):
        make_job(run_token="not-a-uuid", run_claimed_at=TIME)


def test_run_claim_time_is_normalized_to_utc():
    job = make_job(run_token=uuid.uuid4(), run_claimed_at=TIME)

    assert job.run_claimed_at == TIME.astimezone(timezone.utc)
    assert job.run_claimed_at.utcoffset() == timedelta(0)


@pytest.mark.parametrize("field", ["run_claimed_at", "finalized_at"])
def test_naive_run_and_finalization_times_rejected(field):
    extra = {"run_token": uuid.uuid4()} if field == "run_claimed_at" else {}

    with pytest.raises(ValueError):
        make_job(
            status=ExtractionJobStatus.COMPLETED,
            **extra,
            **{field: datetime(2026, 11, 29, 10, 30)},
        )


def test_finalized_job_is_reported_as_finalized():
    job = make_job(status=ExtractionJobStatus.COMPLETED, finalized_at=TIME)

    assert job.is_finalized is True
    assert job.finalized_at == TIME.astimezone(timezone.utc)


def test_finalization_reason_requires_finalized_job():
    with pytest.raises(ValueError, match="requires a finalized job"):
        make_job(finalization_reason="Gave up retrying")


@pytest.mark.parametrize("reason", ["", "   ", 5])
def test_blank_finalization_reason_rejected(reason):
    with pytest.raises(ValueError):
        make_job(
            status=ExtractionJobStatus.COMPLETED,
            finalized_at=TIME,
            finalization_reason=reason,
        )


@pytest.mark.parametrize(
    "status",
    [ExtractionJobStatus.PENDING, ExtractionJobStatus.PROCESSING],
)
def test_finalized_job_must_be_completed_or_failed(status):
    with pytest.raises(ValueError, match="completed or failed"):
        make_job(status=status, finalized_at=TIME)


def test_finalized_job_cannot_be_owned_by_a_run():
    with pytest.raises(ValueError, match="cannot be owned"):
        make_job(
            status=ExtractionJobStatus.COMPLETED,
            finalized_at=TIME,
            run_token=uuid.uuid4(),
            run_claimed_at=TIME,
        )


def test_failed_job_can_be_finalized_with_a_reason():
    job = make_job(
        status=ExtractionJobStatus.FAILED,
        finalized_at=TIME,
        finalization_reason="Document is corrupt",
    )

    assert job.finalization_reason == "Document is corrupt"
