
from pathlib import Path
import sqlite3
import uuid

import pytest

from researchvault.database.connection import (
    get_connection,
    initialize_database
)
from researchvault.models.document import Document
from researchvault.models.document_contents import (
    ContentStatus,
    DocumentContent,
    ProcessingStage
)
from researchvault.models.document_version import DocumentVersion
from researchvault.models.exceptions import (
    DocumentNotFoundError,
    DocumentVersionNotFoundError,
    VersionNotReadyError,
    VersionAlreadySupersededError,
    VersionOwnershipError,
    VersionActivationError,
)
from researchvault.repositories.document_repository import DocumentRepository
from researchvault.repositories.document_content_repository import (
    DocumentContentRepository
)
from researchvault.repositories.document_version_repository import (
    DocumentVersionRepository
)
from researchvault.services.document_version_service import (
    DocumentVersionService
)


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    initialize_database(path)
    return path


@pytest.fixture
def service(db_path):
    return DocumentVersionService(db_path)


@pytest.fixture
def document_repo(db_path):
    return DocumentRepository(db_path)


@pytest.fixture
def content_repo(db_path):
    return DocumentContentRepository(db_path)


@pytest.fixture
def version_repo(db_path):
    return DocumentVersionRepository(db_path)


def create_version(
    document_repo,
    content_repo,
    version_repo,
    filename="research.pdf",
    content_status=ContentStatus.READY
):
    document = document_repo.create_document(
        Document(filename=filename)
    )

    content = DocumentContent(
        content_hash=uuid.uuid4().hex * 2,
        storage_path=__import__("pathlib").Path(
            f"storage/{uuid.uuid4()}.pdf"
        )
    )

    content_repo.create_content(content)

    if content_status == ContentStatus.READY:
        content_repo.update_content_status(
            content.id,
            ContentStatus.READY
        )

    elif content_status == ContentStatus.PROCESSING:
        content_repo.update_content_status(
            content.id,
            ContentStatus.PROCESSING,
            ProcessingStage.EMBEDDING
        )

    elif content_status == ContentStatus.FAILED:
        content_repo.update_content_status(
            content.id,
            ContentStatus.FAILED,
            ProcessingStage.EMBEDDING,
            "Embedding failed"
        )

    version = DocumentVersion(
        document_id=document.id,
        content_id=content.id
    )

    version_repo.create_version(version)

    return document, content, version

def create_version_for_document(
    document,
    content_repo,
    version_repo,
    content_status=ContentStatus.READY
):
    content = DocumentContent(
        content_hash=uuid.uuid4().hex * 2,
        storage_path=Path(f"storage/{uuid.uuid4()}.pdf")
    )

    content_repo.create_content(content)

    if content_status == ContentStatus.READY:
        content_repo.update_content_status(
            content.id,
            ContentStatus.READY
        )

    elif content_status == ContentStatus.PROCESSING:
        content_repo.update_content_status(
            content.id,
            ContentStatus.PROCESSING,
            ProcessingStage.EMBEDDING
        )

    elif content_status == ContentStatus.FAILED:
        content_repo.update_content_status(
            content.id,
            ContentStatus.FAILED,
            ProcessingStage.EMBEDDING,
            "Embedding failed"
        )

    version = DocumentVersion(
        document_id=document.id,
        content_id=content.id
    )

    version_repo.create_version(version)

    return content, version


def get_active_version_id(db_path, document_id):
    connection = get_connection(db_path)

    try:
        row = connection.execute(
            """
            SELECT active_version_id
            FROM documents
            WHERE id = ?
            """,
            (str(document_id),)
        ).fetchone()

        return row["active_version_id"]

    finally:
        connection.close()


# --------------------------------------------------
# Successful activation
# --------------------------------------------------

def test_activate_version_without_previous_active(
    db_path,
    service,
    document_repo,
    content_repo,
    version_repo
):
    document, _, version = create_version(
        document_repo, content_repo, version_repo
    )

    activated = service.activate_version(
        document.id,
        version.id
    )

    assert activated.id == version.id
    assert activated.superseded_at is None

    assert get_active_version_id(db_path, document.id) == str(version.id)


def test_activate_version_replaces_previous_active(
    db_path,
    service,
    document_repo,
    content_repo,
    version_repo
):
    document, _, version1 = create_version(
        document_repo, content_repo, version_repo
    )

    document_repo  # Existing fixture is intentionally reused.

    service.activate_version(document.id, version1.id)

    content2 = DocumentContent(
        content_hash=uuid.uuid4().hex * 2,
        storage_path=__import__("pathlib").Path("storage/version2.pdf")
    )
    content_repo.create_content(content2)
    content_repo.update_content_status(
        content2.id,
        ContentStatus.READY
    )

    version2 = DocumentVersion(
        document_id=document.id,
        content_id=content2.id
    )
    version_repo.create_version(version2)

    activated = service.activate_version(
        document.id,
        version2.id
    )

    old_version = version_repo.get_version_by_id(version1.id)

    assert activated.id == version2.id
    assert activated.superseded_at is None

    assert old_version.superseded_at is not None
    assert get_active_version_id(db_path, document.id) == str(version2.id)


# --------------------------------------------------
# Missing records
# --------------------------------------------------

def test_activate_nonexistent_document(
    service,
    document_repo,
    content_repo,
    version_repo
):
    _, _, version = create_version(
        document_repo, content_repo, version_repo
    )

    with pytest.raises(DocumentNotFoundError):
        service.activate_version(uuid.uuid4(), version.id)


def test_activate_nonexistent_version(
    service,
    document_repo
):
    document = document_repo.create_document(
        Document(filename="research.pdf")
    )

    with pytest.raises(DocumentVersionNotFoundError):
        service.activate_version(document.id, uuid.uuid4())


# --------------------------------------------------
# Ownership
# --------------------------------------------------

def test_reject_version_belonging_to_another_document(
    db_path,
    service,
    document_repo,
    content_repo,
    version_repo
):
    document1, _, version = create_version(
        document_repo, content_repo, version_repo
    )

    document2 = document_repo.create_document(
        Document(filename="another.pdf")
    )

    with pytest.raises(VersionOwnershipError):
        service.activate_version(document2.id, version.id)

    assert get_active_version_id(db_path, document1.id) is None
    assert get_active_version_id(db_path, document2.id) is None


# --------------------------------------------------
# Content readiness
# --------------------------------------------------

@pytest.mark.parametrize(
    "status",
    [
        ContentStatus.UPLOADED,
        ContentStatus.PROCESSING,
        ContentStatus.FAILED
    ]
)
def test_reject_non_ready_content(
    db_path,
    service,
    document_repo,
    content_repo,
    version_repo,
    status
):
    document, _, version = create_version(
        document_repo,
        content_repo,
        version_repo,
        content_status=status
    )

    with pytest.raises(VersionNotReadyError):
        service.activate_version(document.id, version.id)

    assert get_active_version_id(db_path, document.id) is None



def test_failed_activation_preserves_previous_active_version(
    db_path,
    service,
    document_repo,
    content_repo,
    version_repo
):
    document = document_repo.create_document(
        Document(filename="research.pdf")
    )

    # Both versions belong to the SAME document.
    _, version1 = create_version_for_document(
        document,
        content_repo,
        version_repo
    )

    _, version2 = create_version_for_document(
        document,
        content_repo,
        version_repo,
        content_status=ContentStatus.PROCESSING
    )

    # Activate the first version.
    service.activate_version(document.id, version1.id)

    # Attempt to activate a version whose content is processing.
    with pytest.raises(VersionNotReadyError):
        service.activate_version(document.id, version2.id)

    old_version = version_repo.get_version_by_id(version1.id)

    assert get_active_version_id(db_path, document.id) == str(version1.id)
    assert old_version.superseded_at is None



# --------------------------------------------------
# Superseded versions
# --------------------------------------------------

def test_reject_already_superseded_version(
    db_path,
    service,
    document_repo,
    content_repo,
    version_repo
):
    document, _, version = create_version(
        document_repo, content_repo, version_repo
    )

    version_repo.supersede_version(version.id)

    with pytest.raises(VersionAlreadySupersededError):
        service.activate_version(document.id, version.id)

    assert get_active_version_id(db_path, document.id) is None


# --------------------------------------------------
# Idempotency
# --------------------------------------------------

def test_activating_already_active_version_is_idempotent(
    db_path,
    service,
    document_repo,
    content_repo,
    version_repo
):
    document, _, version = create_version(
        document_repo, content_repo, version_repo
    )

    first = service.activate_version(document.id, version.id)
    second = service.activate_version(document.id, version.id)

    assert first.id == second.id
    assert first.superseded_at is None
    assert second.superseded_at is None

    assert get_active_version_id(db_path, document.id) == str(version.id)


# --------------------------------------------------
# Atomic rollback
# --------------------------------------------------

def test_activation_rolls_back_when_active_pointer_update_fails(
    db_path,
    service,
    document_repo,
    content_repo,
    version_repo
):
    document = document_repo.create_document(
    Document(filename="research.pdf")
)

    _, version1 = create_version_for_document(
        document,
        content_repo,
        version_repo
    )

    _, version2 = create_version_for_document(
        document,
        content_repo,
        version_repo
    )

    service.activate_version(document.id, version1.id)

    connection = get_connection(db_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER reject_active_version_update
            BEFORE UPDATE OF active_version_id ON documents
            BEGIN
                SELECT RAISE(ABORT, 'Simulated activation failure');
            END;
            """
        )
        connection.commit()

    finally:
        connection.close()

    with pytest.raises(sqlite3.IntegrityError):
        service.activate_version(document.id, version2.id)

    old_version = version_repo.get_version_by_id(version1.id)
    new_version = version_repo.get_version_by_id(version2.id)

    assert get_active_version_id(db_path, document.id) == str(version1.id)

    # The earlier superseding UPDATE must have rolled back.
    assert old_version.superseded_at is None

    # The target version must remain untouched.
    assert new_version.superseded_at is None
