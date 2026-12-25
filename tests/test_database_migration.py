"""
Migration from the original (unversioned) schema to schema version 2.

The legacy database is created from tests/fixtures/schema_v1.sql, a verbatim
copy of schema.sql from before generations and finalization existed.
"""

import re
import sqlite3
from pathlib import Path

import pytest

from researchvault.database.connection import get_connection, initialize_database
from researchvault.database.migrations import (
    LATEST_SCHEMA_VERSION,
    apply_migrations,
    get_schema_version,
)
from tests.db_helpers import NOW, config_hash

V1_SCHEMA = Path(__file__).parent / "fixtures" / "schema_v1.sql"

LEGACY_UPDATED_AT = "2026-12-01T12:00:00+00:00"


def legacy_insert_job(conn, job_id, content_id, status, total_pages, version):
    conn.execute(
        """
        INSERT INTO extraction_jobs (
            id, content_id, extractor_name, extractor_version, config_json,
            config_hash, status, total_pages, created_at, updated_at
        )
        VALUES (?, ?, 'pymupdf', ?, '{}', ?, ?, ?, ?, ?)
        """,
        (job_id, content_id, version, config_hash(), status, total_pages, NOW, LEGACY_UPDATED_AT),
    )


def legacy_insert_page(conn, page_id, job_id, number, status):
    failed = status in ("retryable_failure", "permanent_failure")
    conn.execute(
        """
        INSERT INTO page_extractions (
            id, job_id, page_number, status, text, method,
            error_type, error_message, attempt_count,
            processing_started_at, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 2, ?, ?, ?)
        """,
        (
            page_id,
            job_id,
            number,
            status,
            f"text of {page_id}" if status == "succeeded" else None,
            "native_text" if status == "succeeded" else None,
            "TimeoutError" if failed else None,
            f"error on {page_id}" if failed else None,
            NOW if status == "processing" else None,
            NOW,
            LEGACY_UPDATED_AT,
        ),
    )


# job id -> (status, total_pages, [page statuses])
LEGACY_JOBS = {
    "job-complete-terminal": ("completed", 3, ["succeeded", "permanent_failure", "needs_ocr"]),
    "job-complete-retryable": ("completed", 2, ["succeeded", "retryable_failure"]),
    "job-complete-empty": ("completed", 0, []),
    "job-complete-missing-pages": ("completed", 3, ["succeeded", "succeeded"]),
    "job-failed": ("failed", None, []),
    "job-pending": ("pending", None, []),
    "job-processing": ("processing", 2, ["succeeded", "processing"]),
}


@pytest.fixture
def legacy_db(tmp_path):
    """A version-1 database holding one job per interesting situation."""
    db_path = tmp_path / "legacy.db"

    conn = sqlite3.connect(db_path)
    conn.executescript(V1_SCHEMA.read_text(encoding="utf-8"))
    conn.execute("PRAGMA foreign_keys = ON")

    conn.execute(
        """
        INSERT INTO document_contents (
            id, content_hash, storage_path, status, created_at, updated_at
        )
        VALUES ('content-1', ?, 'storage/content-1', 'uploaded', ?, ?)
        """,
        ("a" * 64, NOW, NOW),
    )

    for index, (job_id, (status, total, pages)) in enumerate(LEGACY_JOBS.items()):
        legacy_insert_job(conn, job_id, "content-1", status, total, f"1.{index}")
        for number, page_status in enumerate(pages, start=1):
            legacy_insert_page(conn, f"{job_id}:page-{number}", job_id, number, page_status)

    conn.commit()
    conn.close()
    return db_path


def snapshot(db_path, query):
    conn = get_connection(db_path)
    try:
        return [tuple(row) for row in conn.execute(query)]
    finally:
        conn.close()


PAGES_QUERY = "SELECT * FROM page_extractions ORDER BY id"


# ---------------------------------------------------------
# The legacy fixture really is the old schema
# ---------------------------------------------------------

def test_legacy_database_is_unversioned_and_has_no_generations(legacy_db):
    conn = sqlite3.connect(legacy_db)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(extraction_jobs)")]
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.close()

    assert version == 0
    assert "generation" not in columns
    assert "finalized_at" not in columns


# ---------------------------------------------------------
# Data is preserved
# ---------------------------------------------------------

def test_migration_stamps_latest_version(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    assert get_schema_version(conn) == LATEST_SCHEMA_VERSION == 2
    conn.close()


def test_job_ids_are_preserved_and_become_generation_one(legacy_db):
    initialize_database(legacy_db)

    rows = snapshot(legacy_db, "SELECT id, generation FROM extraction_jobs ORDER BY id")

    assert {row[0] for row in rows} == set(LEGACY_JOBS)
    assert {row[1] for row in rows} == {1}


def test_job_fields_are_preserved(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    rows = {row["id"]: row for row in conn.execute("SELECT * FROM extraction_jobs")}
    conn.close()

    for job_id, (status, total, _) in LEGACY_JOBS.items():
        row = rows[job_id]
        assert row["status"] == status
        assert row["total_pages"] == total
        assert row["content_id"] == "content-1"
        assert row["extractor_name"] == "pymupdf"
        assert row["config_json"] == "{}"
        assert row["config_hash"] == config_hash()
        assert row["created_at"] == NOW
        assert row["updated_at"] == LEGACY_UPDATED_AT
        assert row["run_token"] is None
        assert row["run_claimed_at"] is None
        assert row["finalization_reason"] is None


def test_page_records_are_untouched(legacy_db):
    before = snapshot(legacy_db, PAGES_QUERY)

    initialize_database(legacy_db)

    assert snapshot(legacy_db, PAGES_QUERY) == before
    assert len(before) == sum(len(pages) for *_, pages in LEGACY_JOBS.values())


def test_page_text_and_error_details_are_preserved(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    ok = conn.execute(
        "SELECT * FROM page_extractions WHERE id = 'job-complete-terminal:page-1'"
    ).fetchone()
    failed = conn.execute(
        "SELECT * FROM page_extractions WHERE id = 'job-complete-retryable:page-2'"
    ).fetchone()
    conn.close()

    assert ok["text"] == "text of job-complete-terminal:page-1"
    assert ok["method"] == "native_text"
    assert failed["status"] == "retryable_failure"
    assert failed["error_type"] == "TimeoutError"
    assert failed["error_message"] == "error on job-complete-retryable:page-2"
    assert failed["attempt_count"] == 2


def test_page_to_job_relationships_survive(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    orphans = conn.execute(
        """
        SELECT p.id FROM page_extractions p
        LEFT JOIN extraction_jobs j ON j.id = p.job_id
        WHERE j.id IS NULL
        """
    ).fetchall()
    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    conn.close()

    assert orphans == []
    assert violations == []


def test_foreign_keys_are_enforced_again_after_migration(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO page_extractions (
                id, job_id, page_number, status, created_at, updated_at
            )
            VALUES ('orphan', 'no-such-job', 1, 'pending', ?, ?)
            """,
            (NOW, NOW),
        )
    conn.close()


def test_cascade_delete_still_works_for_unfinished_jobs(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    with conn:
        conn.execute("DELETE FROM extraction_jobs WHERE id = 'job-processing'")
    remaining = conn.execute(
        "SELECT COUNT(*) FROM page_extractions WHERE job_id = 'job-processing'"
    ).fetchone()[0]
    conn.close()

    assert remaining == 0


# ---------------------------------------------------------
# Finalization during migration
# ---------------------------------------------------------

def finalized_ids(db_path):
    return {
        row[0]
        for row in snapshot(
            db_path, "SELECT id FROM extraction_jobs WHERE finalized_at IS NOT NULL"
        )
    }


def test_only_completed_jobs_with_all_terminal_pages_are_finalized(legacy_db):
    initialize_database(legacy_db)

    assert finalized_ids(legacy_db) == {"job-complete-terminal", "job-complete-empty"}


def test_finalized_migrated_jobs_keep_their_own_timestamp(legacy_db):
    initialize_database(legacy_db)

    rows = snapshot(
        legacy_db,
        "SELECT finalized_at FROM extraction_jobs WHERE finalized_at IS NOT NULL",
    )

    assert {row[0] for row in rows} == {LEGACY_UPDATED_AT}


def test_completed_job_with_retryable_pages_stays_open_and_retryable(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    job = conn.execute(
        "SELECT status, finalized_at FROM extraction_jobs WHERE id = 'job-complete-retryable'"
    ).fetchone()
    page = conn.execute(
        "SELECT status, error_type FROM page_extractions "
        "WHERE id = 'job-complete-retryable:page-2'"
    ).fetchone()
    conn.close()

    assert job["status"] == "completed"
    assert job["finalized_at"] is None
    assert page["status"] == "retryable_failure"
    assert page["error_type"] == "TimeoutError"


@pytest.mark.parametrize(
    "job_id",
    ["job-failed", "job-pending", "job-processing", "job-complete-missing-pages"],
)
def test_other_jobs_are_never_finalized(legacy_db, job_id):
    initialize_database(legacy_db)

    assert job_id not in finalized_ids(legacy_db)


def test_migrated_open_job_can_continue_and_be_finalized_later(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    with conn:
        conn.execute(
            "UPDATE page_extractions SET status = 'succeeded', text = 't', method = 'm', "
            "error_type = NULL, error_message = NULL WHERE id = 'job-complete-retryable:page-2'"
        )
        conn.execute(
            "UPDATE extraction_jobs SET finalized_at = ? WHERE id = 'job-complete-retryable'",
            (NOW,),
        )
    conn.close()

    assert "job-complete-retryable" in finalized_ids(legacy_db)


def test_migrated_finalized_jobs_are_immutable(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    with pytest.raises(sqlite3.IntegrityError, match="finalized"):
        conn.execute(
            "UPDATE page_extractions SET text = 'x' "
            "WHERE id = 'job-complete-terminal:page-1'"
        )
    conn.close()


# ---------------------------------------------------------
# Migrated schema equals a fresh schema
# ---------------------------------------------------------

def schema_shape(db_path):
    conn = get_connection(db_path)
    try:
        shape = {}
        for table in ("extraction_jobs", "page_extractions"):
            shape[table] = {
                "columns": [tuple(row)[1:] for row in conn.execute(f"PRAGMA table_info({table})")],
                "foreign_keys": [
                    tuple(row)[2:] for row in conn.execute(f"PRAGMA foreign_key_list({table})")
                ],
                "indexes": sorted(
                    (
                        row["name"],
                        row["unique"],
                        row["partial"],
                        tuple(
                            col["name"]
                            for col in conn.execute(f"PRAGMA index_info({row['name']})")
                        ),
                    )
                    for row in conn.execute(f"PRAGMA index_list({table})")
                    if not row["name"].startswith("sqlite_autoindex")
                    or row["unique"]
                ),
            }
        shape["triggers"] = sorted(
            (row["name"], re.sub(r"\s+", " ", row["sql"]).strip())
            for row in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")
        )
        shape["user_version"] = get_schema_version(conn)
        return shape
    finally:
        conn.close()


def test_migrated_schema_matches_fresh_schema(legacy_db, tmp_path):
    fresh_db = tmp_path / "fresh.db"
    initialize_database(fresh_db)
    initialize_database(legacy_db)

    migrated = schema_shape(legacy_db)
    fresh = schema_shape(fresh_db)

    assert migrated["extraction_jobs"]["columns"] == fresh["extraction_jobs"]["columns"]
    assert migrated == fresh


def test_migrated_database_enforces_the_new_constraints(legacy_db):
    initialize_database(legacy_db)

    conn = get_connection(legacy_db)

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE extraction_jobs SET generation = 0 WHERE id = 'job-pending'")

    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE extraction_jobs SET run_token = 'x' WHERE id = 'job-pending'")

    # Generation 1 of each identity is unfinished or frozen, so a second open
    # generation of the same identity is refused.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO extraction_jobs (
                id, content_id, extractor_name, extractor_version, config_json,
                config_hash, generation, status, created_at, updated_at
            )
            SELECT 'dup', content_id, extractor_name, extractor_version, config_json,
                   config_hash, 2, 'pending', created_at, updated_at
            FROM extraction_jobs WHERE id = 'job-pending'
            """
        )
    conn.close()


# ---------------------------------------------------------
# Safe to run more than once, and atomic
# ---------------------------------------------------------

def test_migration_is_idempotent(legacy_db):
    initialize_database(legacy_db)
    jobs = snapshot(legacy_db, "SELECT * FROM extraction_jobs ORDER BY id")
    pages = snapshot(legacy_db, PAGES_QUERY)

    initialize_database(legacy_db)
    initialize_database(legacy_db)

    assert snapshot(legacy_db, "SELECT * FROM extraction_jobs ORDER BY id") == jobs
    assert snapshot(legacy_db, PAGES_QUERY) == pages


def test_apply_migrations_is_a_noop_at_latest_version(legacy_db):
    initialize_database(legacy_db)
    before = snapshot(legacy_db, "SELECT * FROM extraction_jobs ORDER BY id")

    conn = get_connection(legacy_db)
    apply_migrations(conn)
    conn.close()

    assert snapshot(legacy_db, "SELECT * FROM extraction_jobs ORDER BY id") == before


def test_migration_does_not_refinalize_or_alter_existing_finalization(legacy_db):
    initialize_database(legacy_db)
    first = finalized_ids(legacy_db)

    # A second run must not touch what the first run froze or left open.
    initialize_database(legacy_db)

    assert finalized_ids(legacy_db) == first


def test_failed_migration_rolls_back_completely(legacy_db):
    # An orphaned page makes the foreign key check fail inside the migration.
    conn = sqlite3.connect(legacy_db)
    conn.execute("PRAGMA foreign_keys = OFF")
    legacy_insert_page(conn, "orphan-page", "missing-job", 1, "pending")
    conn.commit()
    conn.close()

    jobs_before = snapshot(legacy_db, "SELECT * FROM extraction_jobs ORDER BY id")
    pages_before = snapshot(legacy_db, PAGES_QUERY)

    with pytest.raises(sqlite3.IntegrityError, match="foreign keys"):
        initialize_database(legacy_db)

    conn = get_connection(legacy_db)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(extraction_jobs)")]
    version = get_schema_version(conn)
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    foreign_keys_on = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.close()

    assert "generation" not in columns
    assert version == 0
    assert "extraction_jobs_v2" not in tables
    assert foreign_keys_on == 1
    assert snapshot(legacy_db, "SELECT * FROM extraction_jobs ORDER BY id") == jobs_before
    assert snapshot(legacy_db, PAGES_QUERY) == pages_before


# ---------------------------------------------------------
# Other starting points
# ---------------------------------------------------------

def test_fresh_database_is_created_at_latest_version(tmp_path):
    db_path = tmp_path / "fresh.db"

    initialize_database(db_path)

    conn = get_connection(db_path)
    assert get_schema_version(conn) == LATEST_SCHEMA_VERSION
    conn.close()


def test_database_without_extraction_tables_gets_the_latest_schema(tmp_path):
    db_path = tmp_path / "ingestion_only.db"

    conn = sqlite3.connect(db_path)
    conn.executescript(V1_SCHEMA.read_text(encoding="utf-8"))
    conn.executescript("DROP TABLE page_extractions; DROP TABLE extraction_jobs;")
    conn.close()

    initialize_database(db_path)

    conn = get_connection(db_path)
    columns = [row[1] for row in conn.execute("PRAGMA table_info(extraction_jobs)")]
    assert "generation" in columns
    assert get_schema_version(conn) == LATEST_SCHEMA_VERSION
    conn.close()


def test_initialize_database_is_repeatable_on_a_fresh_database(tmp_path):
    db_path = tmp_path / "fresh.db"

    initialize_database(db_path)
    initialize_database(db_path)

    conn = get_connection(db_path)
    assert get_schema_version(conn) == LATEST_SCHEMA_VERSION
    conn.close()
