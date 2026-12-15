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
