
from datetime import datetime, timezone
import sqlite3
from pathlib import Path
from uuid import uuid4

import pytest

from researchvault.models.extraction_enums import (
    ExtractionJobStatus,
    PageExtractionStatus,
)
from researchvault.models.extraction_job import ExtractionJob
from researchvault.models.page_extraction import PageExtraction


@pytest.fixture
def extraction_db_path(tmp_path: Path) -> Path:
    db_path = tmp_path / "extraction_test.db"

    schema_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "researchvault"
        / "database"
        / "schema.sql"
    )

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(schema_path.read_text(encoding="utf-8"))

        now = "2026-12-20T00:00:00+00:00"

        conn.execute(
            """
            INSERT INTO document_contents (
                id,
                content_hash,
                storage_path,
                status,
                processing_stage,
                error_message,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid4()),
                "a" * 64,
                "aa/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "uploaded",
                None,
                None,
                now,
                now,
            ),
        )

    return db_path


@pytest.fixture
def extraction_content_id(extraction_db_path: Path):
    with sqlite3.connect(extraction_db_path) as conn:
        row = conn.execute(
            "SELECT id FROM document_contents LIMIT 1"
        ).fetchone()

    from uuid import UUID
    return UUID(row[0])


#The two make_* fixtures return factory functions, not objects
@pytest.fixture
def make_extraction_job(extraction_content_id):
    def _make_job(**overrides):
        values = {
            "content_id": extraction_content_id,
            "extractor_name": "pymupdf",
            "extractor_version": "1.0",
            "config_json": '{"page_mode":"default"}',
            "status": ExtractionJobStatus.PENDING,
            "total_pages": None,
        }

        values.update(overrides)

        return ExtractionJob(**values)

    return _make_job



@pytest.fixture
def make_page_extraction():
    def factory(job_id=None, page_number=1, **overrides):
        status = overrides.get(
            "status",
            PageExtractionStatus.PENDING,
        )

        values = {
            "job_id": job_id or uuid4(),
            "page_number": page_number,
            "status": status,
            "text": None,
            "method": None,
            "error_type": None,
            "error_message": None,
            "attempt_count": 0,
            "processing_started_at": (
                datetime.now(timezone.utc)
                if status == PageExtractionStatus.PROCESSING
                else None
            ),
        }

        values.update(overrides)

        return PageExtraction(**values)

    return factory
