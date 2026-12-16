import hashlib
import sqlite3
import uuid

import pytest

from researchvault.database.connection import get_connection, initialize_database


NOW = "2026-12-15T10:00:00+00:00"


@pytest.fixture
def db_connection(tmp_path):
    db_path = tmp_path / "test_researchvault.db"
    initialize_database(db_path)
    connection = get_connection(db_path)
    yield connection
    connection.close()


def insert_content(connection):
    content_id = str(uuid.uuid4())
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


def insert_job(connection, content_id, **overrides):
    values = {
        "id": str(uuid.uuid4()),
        "content_id": content_id,
        "extractor_name": "pymupdf",
        "extractor_version": "1.0.0",
        "config_json": "{}",
        "config_hash": hashlib.sha256(b"{}").hexdigest(),
        "status": "pending",
        "total_pages": None,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    connection.execute(
        """
        INSERT INTO extraction_jobs (
            id, content_id, extractor_name, extractor_version,
            config_json, config_hash, status, total_pages,
            created_at, updated_at
        )
        VALUES (
            :id, :content_id, :extractor_name, :extractor_version,
            :config_json, :config_hash, :status, :total_pages,
            :created_at, :updated_at
        )
        """,
        values,
    )
    return values["id"]


def insert_page(connection, job_id, **overrides):
    values = {
        "id": str(uuid.uuid4()),
        "job_id": job_id,
        "page_number": 1,
        "status": "pending",
        "text": None,
        "method": None,
        "error_type": None,
        "error_message": None,
        "attempt_count": 0,
        "created_at": NOW,
        "updated_at": NOW,
    }
    values.update(overrides)
    connection.execute(
        """
        INSERT INTO page_extractions (
            id, job_id, page_number, status, text, method,
            error_type, error_message, attempt_count, created_at, updated_at
        )
        VALUES (
            :id, :job_id, :page_number, :status, :text, :method,
            :error_type, :error_message, :attempt_count, :created_at, :updated_at
        )
        """,
        values,
    )
    return values["id"]


def test_extraction_tables_created(db_connection):
    tables = {
        row["name"]
        for row in db_connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }
    assert {"extraction_jobs", "page_extractions"}.issubset(tables)


def test_valid_job_and_page_can_be_inserted(db_connection):
    content_id = insert_content(db_connection)
    job_id = insert_job(db_connection, content_id, total_pages=3)
    page_id = insert_page(
        db_connection,
        job_id,
        page_number=1,
        status="succeeded",
        text="",
        method="native_text",
        attempt_count=1,
    )

    row = db_connection.execute(
        "SELECT * FROM page_extractions WHERE id = ?", (page_id,)
    ).fetchone()
    assert row["job_id"] == job_id
    assert row["text"] == ""


def test_job_requires_existing_content(db_connection):
    with pytest.raises(sqlite3.IntegrityError):
        insert_job(db_connection, str(uuid.uuid4()))


def test_duplicate_extraction_identity_rejected(db_connection):
    content_id = insert_content(db_connection)
    insert_job(db_connection, content_id)

    with pytest.raises(sqlite3.IntegrityError):
        insert_job(db_connection, content_id)


@pytest.mark.parametrize(
    "changed_fields",
    [
        {"extractor_version": "2.0.0"},
        {"extractor_name": "another_extractor"},
        {
            "config_json": '{"ocr":true}',
            "config_hash": hashlib.sha256(b'{"ocr":true}').hexdigest(),
        },
    ],
)
def test_changed_extraction_identity_allows_new_job(db_connection, changed_fields):
    content_id = insert_content(db_connection)
    insert_job(db_connection, content_id)
    second_job_id = insert_job(db_connection, content_id, **changed_fields)
    assert second_job_id


@pytest.mark.parametrize(
    "field,value",
    [
        ("extractor_name", ""),
        ("extractor_version", " "),
        ("config_json", "not json"),
        ("config_json", "[]"),
        ("config_hash", "invalid"),
        ("status", "unknown"),
        ("total_pages", -1),
    ],
)
def test_invalid_job_values_rejected(db_connection, field, value):
    content_id = insert_content(db_connection)
    with pytest.raises(sqlite3.IntegrityError):
        insert_job(db_connection, content_id, **{field: value})


def test_page_requires_existing_job(db_connection):
    with pytest.raises(sqlite3.IntegrityError):
        insert_page(db_connection, str(uuid.uuid4()))


def test_duplicate_page_number_within_job_rejected(db_connection):
    content_id = insert_content(db_connection)
    job_id = insert_job(db_connection, content_id)
    insert_page(db_connection, job_id, page_number=2)

    with pytest.raises(sqlite3.IntegrityError):
        insert_page(db_connection, job_id, page_number=2)


@pytest.mark.parametrize("page_number", [0, -1])
def test_invalid_page_number_rejected(db_connection, page_number):
    content_id = insert_content(db_connection)
    job_id = insert_job(db_connection, content_id)
    with pytest.raises(sqlite3.IntegrityError):
        insert_page(db_connection, job_id, page_number=page_number)


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "unknown"),
        ("attempt_count", -1),
        ("method", ""),
    ],
)
def test_invalid_page_values_rejected(db_connection, field, value):
    content_id = insert_content(db_connection)
    job_id = insert_job(db_connection, content_id)
    with pytest.raises(sqlite3.IntegrityError):
        insert_page(db_connection, job_id, **{field: value})


@pytest.mark.parametrize(
    "status,error_type,error_message",
    [
        ("retryable_failure", None, None),
        ("retryable_failure", "ResourceError", None),
        ("permanent_failure", None, "Unreadable page"),
        ("permanent_failure", " ", "Unreadable page"),
        ("permanent_failure", "ParseError", " "),
    ],
)
def test_failure_status_requires_complete_error_details(
    db_connection, status, error_type, error_message
):
    content_id = insert_content(db_connection)
    job_id = insert_job(db_connection, content_id)
    with pytest.raises(sqlite3.IntegrityError):
        insert_page(
            db_connection,
            job_id,
            status=status,
            error_type=error_type,
            error_message=error_message,
        )


@pytest.mark.parametrize(
    "status",
    ["pending", "processing", "succeeded", "needs_ocr"],
)
def test_non_failure_status_rejects_error_details(db_connection, status):
    content_id = insert_content(db_connection)
    job_id = insert_job(db_connection, content_id)
    with pytest.raises(sqlite3.IntegrityError):
        insert_page(
            db_connection,
            job_id,
            status=status,
            error_type="SomeError",
            error_message="Stale error",
        )


def test_deleting_job_cascades_to_pages(db_connection):
    content_id = insert_content(db_connection)
    job_id = insert_job(db_connection, content_id)
    insert_page(db_connection, job_id)

    db_connection.execute("DELETE FROM extraction_jobs WHERE id = ?", (job_id,))

    count = db_connection.execute(
        "SELECT COUNT(*) AS count FROM page_extractions WHERE job_id = ?",
        (job_id,),
    ).fetchone()["count"]
    assert count == 0


def test_referenced_content_cannot_be_deleted(db_connection):
    content_id = insert_content(db_connection)
    insert_job(db_connection, content_id)

    with pytest.raises(sqlite3.IntegrityError):
        db_connection.execute(
            "DELETE FROM document_contents WHERE id = ?", (content_id,)
        )


def test_indexes_created(db_connection):
    indexes = {
        row["name"]
        for row in db_connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
    }
    assert {
        "idx_extraction_jobs_content_id",
        "idx_extraction_jobs_status",
        "idx_page_extractions_job_id",
        "idx_page_extractions_status",
    }.issubset(indexes)
