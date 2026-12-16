# https://chatgpt.com/s/t_6b2178033e788191828430ae16851510

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import uuid
from typing import Any, Mapping

from researchvault.models.extraction_enums import ExtractionJobStatus


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def is_valid_datetime(dt: datetime) -> bool:
    return (
        isinstance(dt, datetime)
        and dt.tzinfo is not None
        and dt.utcoffset() is not None
    )


def normalize_extraction_config(config: Mapping[str, Any]) -> tuple[str, str]:
    """
    Serialize a configuration deterministically and return (JSON, SHA-256).

    Only JSON-serializable configuration values are supported. Sorting keys
    ensures equivalent mappings produce the same identity regardless of
    insertion order.
    """
    if not isinstance(config, Mapping):
        raise ValueError("Extraction config must be a mapping")

    try:
        config_json = json.dumps(
            config,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("Extraction config must contain valid JSON values") from exc

    config_hash = hashlib.sha256(config_json.encode("utf-8")).hexdigest()
    return config_json, config_hash


@dataclass
class ExtractionJob:
    content_id: uuid.UUID       #for what content this job is running for 
    extractor_name: str         #pymupdf or whatever
    extractor_version: str      #extractor's version
    config_json: str = "{}"     #
    id: uuid.UUID = field(default_factory=uuid.uuid4)           #the job's own id
    status: ExtractionJobStatus = ExtractionJobStatus.PENDING   #overall status of page processing
    total_pages: int | None = None                              #total pages in pdf
    created_at: datetime = field(default_factory=utc_now)       
    updated_at: datetime = field(default_factory=utc_now)
    config_hash: str = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.id, uuid.UUID):
            raise ValueError("Invalid extraction job id type")

        if not isinstance(self.content_id, uuid.UUID):
            raise ValueError("Invalid content id type")

        if not isinstance(self.extractor_name, str) or not self.extractor_name.strip():
            raise ValueError("Extractor name is required")

        if not isinstance(self.extractor_version, str) or not self.extractor_version.strip():
            raise ValueError("Extractor version is required")

        if not isinstance(self.status, ExtractionJobStatus):
            raise ValueError("Invalid extraction job status")

        if self.total_pages is not None:
            if isinstance(self.total_pages, bool) or not isinstance(self.total_pages, int):
                raise ValueError("Total pages must be an integer or None")
            if self.total_pages < 0:
                raise ValueError("Total pages cannot be negative")

        for field_name in ("created_at", "updated_at"):
            value = getattr(self, field_name)
            if not is_valid_datetime(value):
                raise ValueError(
                    f"Naive {field_name} datetime is not allowed; must be timezone-aware."
                )
            setattr(self, field_name, value.astimezone(timezone.utc))

        if not isinstance(self.config_json, str):
            raise ValueError("Extraction config JSON must be a string")

        try:
            parsed_config = json.loads(self.config_json)
        except (json.JSONDecodeError, TypeError) as exc:
            raise ValueError("Extraction config must contain valid JSON") from exc

        if not isinstance(parsed_config, dict):
            raise ValueError("Extraction config JSON must represent an object")

        # Require canonical JSON so the stored configuration and its identity
        # cannot disagree because of whitespace or key ordering.
        canonical_json, self.config_hash = normalize_extraction_config(parsed_config)
        if self.config_json != canonical_json:
            raise ValueError("Extraction config JSON must be normalized")
