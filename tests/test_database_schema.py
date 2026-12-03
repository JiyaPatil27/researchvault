import hashlib
import sqlite3
import uuid
import pytest

from researchvault.database.connection import (
    get_connection,
    initialize_database,
)


@pytest.fixture
def db_connection(tmp_path):
    db_path = tmp_path / "test_researchvault.db"

    initialize_database(db_path)
    connection = get_connection(db_path)

    yield connection

    connection.close()


def test_all_tables_created(db_connection):

    rows = db_connection.execute("""
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
    """).fetchall()

    tables = {row["name"] for row in rows}

    assert {
        "documents",
        "document_contents",
        "document_versions"
    }.issubset(tables)


def test_duplicate_content_hash_rejected(db_connection, tmp_path):

    content = b"ResearchVault sample PDF"
    content_hash = hashlib.sha256(content).hexdigest()

    db_connection.execute("""
        INSERT INTO document_contents (
            id, content_hash, storage_path,
            status, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        str(uuid.uuid4()),
        content_hash,
        str(tmp_path / "content1"),
        "uploaded",
        "2026-12-01T10:00:00+00:00",
        "2026-12-01T10:00:00+00:00"
    ))

    with pytest.raises(sqlite3.IntegrityError):
        db_connection.execute("""
            INSERT INTO document_contents (
                id, content_hash, storage_path,
                status, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            str(uuid.uuid4()),
            content_hash,
            str(tmp_path / "content2"),
            "uploaded",
            "2026-12-01T10:00:00+00:00",
            "2026-12-01T10:00:00+00:00"
        ))


def test_active_version_must_belong_to_document(db_connection):

    now = "2026-12-01T10:00:00+00:00"

    doc_a = str(uuid.uuid4())
    doc_b = str(uuid.uuid4())
    version_a = str(uuid.uuid4())

    content_id = str(uuid.uuid4())

    db_connection.execute("""
        INSERT INTO documents
        VALUES (?, ?, NULL, ?, ?)
    """, (doc_a, "Document A", now, now))

    db_connection.execute("""
        INSERT INTO documents
        VALUES (?, ?, NULL, ?, ?)
    """, (doc_b, "Document B", now, now))

    db_connection.execute("""
        INSERT INTO document_contents
        VALUES (?, ?, ?, 'uploaded', NULL, NULL, ?, ?)
    """, (
        content_id,
        hashlib.sha256(b"sample").hexdigest(),
        "storage/sample",
        now,
        now
    ))

    db_connection.execute("""
        INSERT INTO document_versions
        VALUES (?, ?, ?, ?, NULL)
    """, (version_a, doc_a, content_id, now))

    with pytest.raises(sqlite3.IntegrityError):
        db_connection.execute("""
            UPDATE documents
            SET active_version_id = ?
            WHERE id = ?
        """, (version_a, doc_b))


def test_referenced_content_cannot_be_deleted(db_connection, tmp_path):
    # First insert a document, content record and version.
    # Then attempt to delete the content record.

    content = b"ResearchVault sample PDF"
    content_hash = hashlib.sha256(content).hexdigest()
    doc_record = uuid.uuid4()
    content_record = uuid.uuid4()

    db_connection.execute("""
        INSERT INTO documents
        VALUES (?, ?, NULL, ?, ?)
    """, (str(doc_record), "Document A", "2026-12-01T10:00:00+00:00", "2026-12-01T10:00:00+00:00"))

    db_connection.execute("""
        INSERT INTO document_contents (
            id, content_hash, storage_path,
            status, created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        str(content_record),
        content_hash,
        str(tmp_path / "content1"),
        "uploaded",
        "2026-12-01T10:00:00+00:00",
        "2026-12-01T10:00:00+00:00"
    ))

    db_connection.execute(
        """
        INSERT INTO document_versions(
            id, document_id, content_id,  created_at
        )
        VALUES(?, ?, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            str(doc_record),
            str(content_record),
            "2026-12-01T10:00:00+00:00"
        )
    )

    with pytest.raises(sqlite3.IntegrityError):
        db_connection.execute("""
            DELETE FROM document_contents
            WHERE id = ?
        """, (str(content_record),))


