
import uuid
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

import pytest

from researchvault.database.connection import (
    get_connection,
    initialize_database
)

from researchvault.models.document_contents import (
    ContentStatus,
    DocumentContent,
    ProcessingStage
)

from researchvault.models.exceptions import ContentNotFoundError

from researchvault.repositories.document_content_repository import (
    DocumentContentRepository
)


@pytest.fixture
def repository(tmp_path):

    db_path = tmp_path / "test.db"

    initialize_database(db_path)

    return DocumentContentRepository(db_path)


def make_content(
    content_hash=None,
    storage_path=None
):
    return DocumentContent(
        content_hash=content_hash or uuid.uuid4().hex * 2,
        storage_path=storage_path or Path("storage/test.pdf")
    )


def test_create_content(repository):

    content = make_content()

    result, created = repository.create_content(content)

    assert created is True
    assert result == content

    fetched = repository.get_content_by_id(content.id)

    assert fetched == content


def test_get_content_by_id(repository):

    content = make_content()
    repository.create_content(content)

    result = repository.get_content_by_id(content.id)

    assert result == content
    assert isinstance(result.id, uuid.UUID)
    assert isinstance(result.storage_path, Path)
    assert isinstance(result.created_at, datetime)
    assert isinstance(result.status, ContentStatus)

def test_get_content_by_id(repository):

    content = make_content()
    repository.create_content(content)

    result = repository.get_content_by_id(content.id)

    assert result == content
    assert isinstance(result.id, uuid.UUID)
    assert isinstance(result.storage_path, Path)
    assert isinstance(result.created_at, datetime)
    assert isinstance(result.status, ContentStatus)


def test_get_content_by_hash(repository):

    content = make_content()
    repository.create_content(content)

    result = repository.get_content_by_hash(content.content_hash)

    assert result == content
    assert result.content_hash == content.content_hash

def test_get_nonexistent_content_by_id(repository):

    result = repository.get_content_by_id(uuid.uuid4())

    assert result is None


def test_get_nonexistent_content_by_hash(repository):

    result = repository.get_content_by_hash("a" * 64)

    assert result is None

def test_duplicate_content_hash_reuses_existing_record(repository):

    original = make_content()

    first_result, first_created = repository.create_content(original)

    duplicate = make_content(
        content_hash=original.content_hash,
        storage_path=Path("storage/another-name.pdf")
    )

    second_result, second_created = repository.create_content(duplicate)

    assert first_created is True
    assert second_created is False

    assert second_result.id == original.id
    assert second_result.content_hash == original.content_hash
    assert second_result.storage_path == original.storage_path
    assert second_result.id != duplicate.id #checking if duplicate entry did not overwrite the existing entry


def test_repeated_duplicate_hash_creates_only_one_record(repository):

    original = make_content()

    repository.create_content(original)

    for _ in range(5):
        duplicate = make_content(
            content_hash=original.content_hash
        )

        result, created = repository.create_content(duplicate)

        assert created is False
        assert result.id == original.id

    connection = get_connection(repository.db_path)

    try:
        count = connection.execute(
            "SELECT COUNT(*) FROM document_contents"
        ).fetchone()[0]

        assert count == 1

    finally:
        connection.close()


def test_different_hash_same_storage_path_rejected(repository):

    content1 = make_content(
        content_hash="a" * 64,
        storage_path=Path("storage/shared.pdf")
    )

    content2 = make_content(
        content_hash="b" * 64,
        storage_path=Path("storage/shared.pdf")
    )

    repository.create_content(content1)

    with pytest.raises(sqlite3.IntegrityError):
        repository.create_content(content2)

    assert repository.get_content_by_hash(content2.content_hash) is None

def test_update_content_to_processing(repository):

    content = make_content()
    repository.create_content(content)

    result = repository.update_content_status(
        content.id,
        ContentStatus.PROCESSING,
        ProcessingStage.EXTRACTION
    )

    assert result.status == ContentStatus.PROCESSING
    assert result.processing_stage == ProcessingStage.EXTRACTION
    assert result.error_message is None

def test_update_content_to_ready(repository):

    content = make_content()
    repository.create_content(content)

    repository.update_content_status(
        content.id,
        ContentStatus.PROCESSING,
        ProcessingStage.EMBEDDING
    )

    result = repository.update_content_status(
        content.id,
        ContentStatus.READY
    )

    assert result.status == ContentStatus.READY
    assert result.processing_stage is None
    assert result.error_message is None

def test_update_content_to_failed(repository):

    content = make_content()
    repository.create_content(content)

    result = repository.update_content_status(
        content.id,
        ContentStatus.FAILED,
        ProcessingStage.EMBEDDING,
        "Embedding generation failed"
    )

    assert result.status == ContentStatus.FAILED
    assert result.processing_stage == ProcessingStage.EMBEDDING
    assert result.error_message == "Embedding generation failed"

def test_update_nonexistent_content(repository):

    with pytest.raises(ContentNotFoundError):
        repository.update_content_status(
            uuid.uuid4(),
            ContentStatus.PROCESSING,
            ProcessingStage.EXTRACTION
        )

def test_invalid_failed_state_rejected(repository):

    content = make_content()
    repository.create_content(content)

    with pytest.raises(sqlite3.IntegrityError):
        repository.update_content_status(
            content.id,
            ContentStatus.FAILED,
            ProcessingStage.EMBEDDING
        )

def test_updated_at_changes(repository):

    content = make_content()
    repository.create_content(content)

    original = repository.get_content_by_id(content.id)

    result = repository.update_content_status(
        content.id,
        ContentStatus.PROCESSING,
        ProcessingStage.EXTRACTION
    )

    assert result.updated_at >= original.updated_at
    assert result.updated_at != original.updated_at
    assert result.created_at == original.created_at

def test_invalid_status_update_preserves_existing_content(repository):

    content = make_content()
    repository.create_content(content)

    with pytest.raises(sqlite3.IntegrityError):
        repository.update_content_status(
            content.id,
            ContentStatus.PROCESSING
        )

    fetched = repository.get_content_by_id(content.id)

    assert fetched.status == ContentStatus.UPLOADED
    assert fetched.processing_stage is None
    assert fetched.error_message is None


def test_duplicate_upload_does_not_overwrite_existing_status(repository):

    original = make_content()
    repository.create_content(original)

    repository.update_content_status(
        original.id,
        ContentStatus.PROCESSING,
        ProcessingStage.EXTRACTION
    )

    duplicate = make_content(
        content_hash=original.content_hash
    )

    result, created = repository.create_content(duplicate)

    assert created is False
    assert result.status == ContentStatus.PROCESSING
    assert result.processing_stage == ProcessingStage.EXTRACTION
    assert result.id == original.id