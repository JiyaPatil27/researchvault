"""
Versioned schema migrations.

The schema version is stored in SQLite's ``PRAGMA user_version``.

* Version 0 / 1: the original schema. It was never stamped, so databases
  created before versioning existed report ``user_version = 0``.
* Version 2:     extraction generations, finalization and run ownership.

``schema.sql`` always describes the *latest* schema and stamps the latest
version, so a fresh database needs no migration. An existing database is
upgraded in place by :func:`apply_migrations` *before* ``schema.sql`` runs,
because ``schema.sql`` is built from ``CREATE ... IF NOT EXISTS`` statements
and therefore cannot alter a table that already exists.

Each migration runs in a single transaction together with its version stamp,
so it either completes or leaves the database untouched, and it cannot be
applied twice.
"""

import sqlite3
from collections.abc import Callable

LATEST_SCHEMA_VERSION = 2


def get_schema_version(connection: sqlite3.Connection) -> int:
    return connection.execute("PRAGMA user_version").fetchone()[0]


def _table_columns(connection: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]


# Frozen copy of the version-2 extraction_jobs table. Migrations describe a
# schema at a point in time, so this deliberately does not import schema.sql.
# A test asserts that a migrated database ends up identical to a fresh one.
_EXTRACTION_JOBS_V2 = """
    CREATE TABLE extraction_jobs_v2 (
        id TEXT PRIMARY KEY,

        content_id TEXT NOT NULL,

        extractor_name TEXT NOT NULL
            CHECK (length(trim(extractor_name)) > 0),

        extractor_version TEXT NOT NULL
            CHECK (length(trim(extractor_version)) > 0),

        config_json TEXT NOT NULL
            CHECK (json_valid(config_json) AND json_type(config_json) = 'object'),

        config_hash TEXT NOT NULL
            CHECK (
                length(config_hash) = 64
                AND config_hash NOT GLOB '*[^0-9a-f]*'
            ),

        generation INTEGER NOT NULL DEFAULT 1
            CHECK (generation >= 1),

        status TEXT NOT NULL
            CHECK (status IN ('pending', 'processing', 'completed', 'failed')),

        total_pages INTEGER
            CHECK (total_pages IS NULL OR total_pages >= 0),

        run_token TEXT,
        run_claimed_at TEXT,

        finalized_at TEXT,
        finalization_reason TEXT,

        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,

        UNIQUE (
            content_id,
            extractor_name,
            extractor_version,
            config_hash,
            generation
        ),

        CHECK ((run_token IS NULL) = (run_claimed_at IS NULL)),

        CHECK (
            finalized_at IS NULL
            OR (run_token IS NULL AND status IN ('completed', 'failed'))
        ),

        CHECK (
            finalization_reason IS NULL
            OR (finalized_at IS NOT NULL AND length(trim(finalization_reason)) > 0)
        ),

        FOREIGN KEY (content_id)
            REFERENCES document_contents(id)
            ON DELETE RESTRICT
    )
"""

# Existing jobs become generation 1. A job is frozen only when that can be
# established safely: it completed, its page records match its page count and
# every page is terminal. Failed, pending and processing jobs stay open, and so
# do completed jobs that still have retryable failures (the old COMPLETED meant
# "one pass finished"), because they may still be retried.
_COPY_JOBS_V1_TO_V2 = """
    INSERT INTO extraction_jobs_v2 (
        id, content_id, extractor_name, extractor_version,
        config_json, config_hash, generation, status, total_pages,
        run_token, run_claimed_at, finalized_at, finalization_reason,
        created_at, updated_at
    )
    SELECT
        j.id, j.content_id, j.extractor_name, j.extractor_version,
        j.config_json, j.config_hash, 1, j.status, j.total_pages,
        NULL, NULL,
        CASE
            WHEN j.status = 'completed'
             AND j.total_pages IS NOT NULL
             AND (
                SELECT COUNT(*) FROM page_extractions p WHERE p.job_id = j.id
             ) = j.total_pages
             AND NOT EXISTS (
                SELECT 1 FROM page_extractions p
                WHERE p.job_id = j.id
                  AND p.status NOT IN (
                      'succeeded', 'permanent_failure', 'needs_ocr'
                  )
             )
            THEN j.updated_at
        END,
        NULL,
        j.created_at, j.updated_at
    FROM extraction_jobs j
"""


def _migrate_to_v2(connection: sqlite3.Connection) -> None:
    """
    Add generations, finalization and run ownership to extraction_jobs.

    SQLite cannot change a UNIQUE constraint in place, so the table is rebuilt
    using the procedure from the SQLite documentation. Only extraction_jobs is
    rebuilt: page_extractions keeps its rows, IDs and foreign key, which refers
    to extraction_jobs by name and therefore resolves to the rebuilt table.
    """
    columns = _table_columns(connection, "extraction_jobs")

    if not columns:
        return  # No extraction tables yet; schema.sql creates the latest ones.

    if "generation" in columns:
        return  # Already has the version-2 shape.

    # Foreign key enforcement can only be switched off outside a transaction.
    connection.execute("PRAGMA foreign_keys = OFF")
    previous_isolation = connection.isolation_level
    connection.isolation_level = None  # we manage the transaction explicitly

    try:
        connection.execute("BEGIN IMMEDIATE")

        try:
            connection.execute(_EXTRACTION_JOBS_V2)
            connection.execute(_COPY_JOBS_V1_TO_V2)
            connection.execute("DROP TABLE extraction_jobs")
            connection.execute(
                "ALTER TABLE extraction_jobs_v2 RENAME TO extraction_jobs"
            )

            violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise sqlite3.IntegrityError(
                    "Migration to schema version 2 would break foreign keys: "
                    f"{[tuple(row) for row in violations]}"
                )

            connection.execute("PRAGMA user_version = 2")
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
    finally:
        connection.isolation_level = previous_isolation
        connection.execute("PRAGMA foreign_keys = ON")


# (target version, migration). A migration must be a no-op when there is
# nothing to migrate and must stamp its version only when it changed something;
# schema.sql stamps the latest version for everything else.
_MIGRATIONS: tuple[tuple[int, Callable[[sqlite3.Connection], None]], ...] = (
    (2, _migrate_to_v2),
)


def apply_migrations(connection: sqlite3.Connection) -> None:
    """Upgrade an existing database in place to the latest schema version."""
    for target_version, migrate in _MIGRATIONS:
        if get_schema_version(connection) < target_version:
            migrate(connection)
