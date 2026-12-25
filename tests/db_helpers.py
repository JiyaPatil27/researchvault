"""Raw-SQL helpers for schema, trigger and migration tests."""

import hashlib
import uuid

NOW = "2026-12-15T10:00:00+00:00"
LATER = "2026-12-16T10:00:00+00:00"

TERMINAL_STATUSES = ("succeeded", "permanent_failure", "needs_ocr")


def new_id() -> str:
    return str(uuid.uuid4())


def config_hash(config_json: str = "{}") -> str:
    return hashlib.sha256(config_json.encode("utf-8")).hexdigest()


def insert_content(connection) -> str:
    content_id = new_id()
    connection.execute(
        """
        INSERT INTO document_contents (
            id, content_hash, storage_path, status, created_at, updated_at
        )
        VALUES (?, ?, ?, 'uploaded', ?, ?)
        """,
        (
            content_id,
            hashlib.sha256(uuid.uuid4().bytes).hexdigest(),
            f"storage/{content_id}",
            NOW,
            NOW,
        ),
    )
    return content_id


def insert_job(connection, content_id, **overrides) -> str:
    """Insert a version-2 extraction job (new columns take their defaults)."""
    values = {
        "id": new_id(),
        "content_id": content_id,
        "extractor_name": "pymupdf",
        "extractor_version": "1.0.0",
        "config_json": "{}",
        "config_hash": config_hash("{}"),
        "generation": 1,
        "status": "pending",
        "total_pages": None,
        "run_token": None,
        "run_claimed_at": None,
        "finalized_at": None,
        "finalization_reason": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    connection.execute(
        """
        INSERT INTO extraction_jobs (
            id, content_id, extractor_name, extractor_version,
            config_json, config_hash, generation, status, total_pages,
            run_token, run_claimed_at, finalized_at, finalization_reason,
            created_at, updated_at
        )
        VALUES (
            :id, :content_id, :extractor_name, :extractor_version,
            :config_json, :config_hash, :generation, :status, :total_pages,
            :run_token, :run_claimed_at, :finalized_at, :finalization_reason,
            :created_at, :updated_at
        )
        """,
        values,
    )
    return values["id"]


def insert_page(connection, job_id, page_number=1, status="pending", **overrides) -> str:
    failed = status in ("retryable_failure", "permanent_failure")
    values = {
        "id": new_id(),
        "job_id": job_id,
        "page_number": page_number,
        "status": status,
        "text": "text" if status == "succeeded" else None,
        "method": "native_text" if status == "succeeded" else None,
        "error_type": "SomeError" if failed else None,
        "error_message": "something went wrong" if failed else None,
        "attempt_count": 0 if status == "pending" else 1,
        "processing_started_at": NOW if status == "processing" else None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    connection.execute(
        """
        INSERT INTO page_extractions (
            id, job_id, page_number, status, text, method,
            error_type, error_message, attempt_count,
            processing_started_at, created_at, updated_at
        )
        VALUES (
            :id, :job_id, :page_number, :status, :text, :method,
            :error_type, :error_message, :attempt_count,
            :processing_started_at, :created_at, :updated_at
        )
        """,
        values,
    )
    return values["id"]


def freeze(connection, job_id, *, status="completed", reason=None, at=LATER):
    """Run the UPDATE that finalizes a job (the triggers validate it)."""
    connection.execute(
        """
        UPDATE extraction_jobs
        SET status = ?, finalized_at = ?, finalization_reason = ?,
            run_token = NULL, run_claimed_at = NULL, updated_at = ?
        WHERE id = ?
        """,
        (status, at, reason, at, job_id),
    )
