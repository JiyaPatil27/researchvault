
from io import BytesIO
import sqlite3

import pytest

from researchvault.database.connection import get_connection, initialize_database
from researchvault.models.document_contents import ContentStatus
from researchvault.models.exceptions import DocumentNotFoundError
from researchvault.repositories.document_content_repository import (
    DocumentContentRepository,
)
from researchvault.repositories.document_repository import DocumentRepository
from researchvault.repositories.document_version_repository import (
    DocumentVersionRepository,
)
from researchvault.services.document_ingestion_service import (
    DocumentIngestionService,
)
from researchvault.storage.file_storage import FileStorage


@pytest.fixture
def setup_ingestion(tmp_path):
    db_path = tmp_path / "test.db"
    storage_dir = tmp_path / "storage"

    initialize_database(db_path)

    storage = FileStorage(storage_dir)

    service = DocumentIngestionService(
        db_path=db_path,
        file_storage=storage,
    )

    return {
        "db_path": db_path,
        "storage": storage,
        "service": service,
    }


def test_ingest_new_document(setup_ingestion):
    service = setup_ingestion["service"]
    db_path = setup_ingestion["db_path"]

    result = service.ingest_document(
        "resume.pdf",
        BytesIO(b"my resume content"),
    )

    assert result.document.filename == "resume.pdf"
    assert result.document.active_version_id is None

    assert result.content.status == ContentStatus.UPLOADED
    assert result.content_reused is False

    assert result.version.document_id == result.document.id
    assert result.version.content_id == result.content.id

    assert setup_ingestion["storage"].verify(
        result.content.content_hash
    )

    # Verify that all three records were persisted.
    connection = get_connection(db_path)

    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM documents"
        ).fetchone()[0] == 1

        assert connection.execute(
            "SELECT COUNT(*) FROM document_contents"
        ).fetchone()[0] == 1

        assert connection.execute(
            "SELECT COUNT(*) FROM document_versions"
        ).fetchone()[0] == 1
    finally:
        connection.close()


def test_ingest_new_version_preserves_active_version(setup_ingestion):
    service = setup_ingestion["service"]
    db_path = setup_ingestion["db_path"]

    first = service.ingest_document(
        "resume.pdf",
        BytesIO(b"version one"),
    )

    # Simulate an already activated version.
    connection = get_connection(db_path)

    try:
        connection.execute(
            """
            UPDATE documents
            SET active_version_id = ?
            WHERE id = ?
            """,
            (str(first.version.id), str(first.document.id)),
        )
        connection.commit()
    finally:
        connection.close()

    second = service.ingest_new_version(
        first.document.id,
        BytesIO(b"version two"),
    )

    assert second.document.id == first.document.id
    assert second.version.id != first.version.id
    assert second.version.content_id == second.content.id

    # Ingestion must not activate the new version.
    assert second.document.active_version_id == first.version.id

    connection = get_connection(db_path)

    try:
        row = connection.execute(
            """
            SELECT active_version_id
            FROM documents
            WHERE id = ?
            """,
            (str(first.document.id),),
        ).fetchone()

        assert row["active_version_id"] == str(first.version.id)

        assert connection.execute(
            "SELECT COUNT(*) FROM document_versions"
        ).fetchone()[0] == 2
    finally:
        connection.close()


def test_duplicate_content_is_reused_across_documents(setup_ingestion):
    service = setup_ingestion["service"]

    first = service.ingest_document(
        "resume_one.pdf",
        BytesIO(b"identical content"),
    )

    second = service.ingest_document(
        "resume_two.pdf",
        BytesIO(b"identical content"),
    )

    # Different logical documents.
    assert first.document.id != second.document.id

    # Same physical content record.
    assert first.content.id == second.content.id
    assert first.content.content_hash == second.content.content_hash

    assert first.version.id != second.version.id
    assert second.content_reused is True


def test_same_document_can_receive_new_version_with_same_content(
    setup_ingestion,
):
    service = setup_ingestion["service"]

    first = service.ingest_document(
        "resume.pdf",
        BytesIO(b"identical content"),
    )

    second = service.ingest_new_version(
        first.document.id,
        BytesIO(b"identical content"),
    )

    assert second.document.id == first.document.id
    assert second.content.id == first.content.id

    # A new version is still created even though content is reused.
    assert second.version.id != first.version.id
    assert second.content_reused is True


def test_reusing_content_does_not_reset_its_status(setup_ingestion):
    service = setup_ingestion["service"]

    first = service.ingest_document(
        "resume.pdf",
        BytesIO(b"same content"),
    )

    # Simulate content that has already completed processing.
    service.content_repository.update_content_status(
        first.content.id,
        ContentStatus.READY,
    )

    second = service.ingest_document(
        "another_resume.pdf",
        BytesIO(b"same content"),
    )

    assert second.content.id == first.content.id
    assert second.content.status == ContentStatus.READY
    assert second.content_reused is True


def test_new_document_database_failure_rolls_back_all_records(
    setup_ingestion,
    monkeypatch,
):
    service = setup_ingestion["service"]
    db_path = setup_ingestion["db_path"]

    def fail_version_creation(*args, **kwargs):
        raise RuntimeError("simulated version creation failure")

    monkeypatch.setattr(
        service.version_repository,
        "create_version",
        fail_version_creation,
    )

    with pytest.raises(RuntimeError, match="simulated version creation failure"):
        service.ingest_document(
            "resume.pdf",
            BytesIO(b"content that will become orphaned"),
        )

    connection = get_connection(db_path)

    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM documents"
        ).fetchone()[0] == 0

        assert connection.execute(
            "SELECT COUNT(*) FROM document_contents"
        ).fetchone()[0] == 0

        assert connection.execute(
            "SELECT COUNT(*) FROM document_versions"
        ).fetchone()[0] == 0
    finally:
        connection.close()

    # The physical file is intentionally not deleted.
    assert len(list(
        setup_ingestion["storage"].storage_dir.rglob("*")
    )) > 0


def test_new_version_for_missing_document_creates_no_database_records(
    setup_ingestion,
):
    service = setup_ingestion["service"]
    db_path = setup_ingestion["db_path"]

    import uuid

    with pytest.raises(DocumentNotFoundError):
        service.ingest_new_version(
            uuid.uuid4(),
            BytesIO(b"orphaned physical file"),
        )

    connection = get_connection(db_path)

    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM documents"
        ).fetchone()[0] == 0

        assert connection.execute(
            "SELECT COUNT(*) FROM document_contents"
        ).fetchone()[0] == 0

        assert connection.execute(
            "SELECT COUNT(*) FROM document_versions"
        ).fetchone()[0] == 0
    finally:
        connection.close()


def test_invalid_filename_does_not_write_to_storage(setup_ingestion):
    service = setup_ingestion["service"]
    storage = setup_ingestion["storage"]

    with pytest.raises(ValueError):
        service.ingest_document(
            "   ",
            BytesIO(b"some content"),
        )

    files = [
        path for path in storage.storage_dir.rglob("*")
        if path.is_file()
    ]

    assert files == []


def test_empty_stream_can_be_ingested(setup_ingestion):
    service = setup_ingestion["service"]

    result = service.ingest_document(
        "empty.pdf",
        BytesIO(b""),
    )

    assert result.content.content_hash == (
        "e3b0c44298fc1c149afbf4c8996fb924"
        "27ae41e4649b934ca495991b7852b855"
    )
    assert result.content.status == ContentStatus.UPLOADED
