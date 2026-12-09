from dataclasses import replace
from datetime import datetime, timezone
import sqlite3
import uuid
import pytest

from researchvault.database.connection import get_connection, initialize_database
from researchvault.models.document import Document
from researchvault.models.exceptions import DocumentNotFoundError
from researchvault.repositories.document_repository import DocumentRepository


@pytest.fixture
def repository(tmp_path):
    db_path = tmp_path / "test.db"

    initialize_database(db_path)

    return DocumentRepository(db_path)


def test_create_document(repository):
    document = Document(filename="research.pdf")

    result = repository.create_document(document)

    assert result == document

    connection = get_connection(repository.db_path)

    try:
        row = connection.execute(
            "SELECT * FROM documents WHERE id = ?",
            (str(document.id),)
        ).fetchone()

        assert row is not None
        assert row["id"] == str(document.id)
        assert row["filename"] == document.filename
        assert row["active_version_id"] is None
        assert row["created_at"] == document.created_at.isoformat()
        assert row["updated_at"] == document.updated_at.isoformat()

    finally:
        connection.close()

def test_create_multiple_docments(repository) :
    document1 = Document(filename= "research.pdf")
    document2 = Document(filename="healthcare.pdf")

    result1 = repository.create_document(document1)
    result2 = repository.create_document(document2)

    connection = get_connection(repository.db_path)

    assert result1 == document1
    assert result2 == document2

    try :
        rows = connection.execute(
            "SELECT * FROM documents"
        ).fetchall()

        assert len(rows) == 2

    finally :
        connection.close()

def test_invalid_document_rejected(repository) :
    with pytest.raises(ValueError, match="File name is required"):
        Document(filename="  ")

def test_valid_document_fetched(repository) :

    connection = get_connection(repository.db_path)

    doc = Document(filename= "research.pdf")

    document = repository.create_document(doc)

    try:
        row = connection.execute(
            "SELECT * FROM documents WHERE id = ?",
            (str(document.id),)
        ).fetchone()
         
        assert row is not None
        assert row["id"] == str(doc.id)
        assert row["filename"] == doc.filename
        assert row["active_version_id"] is None
        assert row["created_at"] == doc.created_at.isoformat()
        assert row["updated_at"] == doc.updated_at.isoformat()
        

    finally:
            connection.close()

def test_invalid_document_returns_empty(repository) :

    connection = get_connection(repository.db_path)

    try:
        row = connection.execute(
            "SELECT * FROM documents WHERE id = ?",
            (str(uuid.uuid4()),)
        ).fetchone()

        assert row is None 
         
    finally:
            connection.close()

def test_get_all_documents_empty(repository):
    assert repository.get_all_documents() == []


def test_get_all_documents(repository):
    document1 = Document(filename="research.pdf")
    document2 = Document(filename="healthcare.pdf")

    repository.create_document(document1)
    repository.create_document(document2)

    documents = repository.get_all_documents()

    assert len(documents) == 2
    assert document1 in documents
    assert document2 in documents


def test_get_document_by_id(repository):
    document = Document(filename="research.pdf")
    repository.create_document(document)

    result = repository.get_document_by_id(document.id)

    assert result == document
    assert isinstance(result.id, uuid.UUID)
    assert isinstance(result.created_at, datetime)
    assert isinstance(result.updated_at, datetime)


def test_get_document_by_id_returns_none(repository):
    result = repository.get_document_by_id(uuid.uuid4())

    assert result is None


def test_document_updated_successfully(repository):
    document = Document(filename="research.pdf")
    repository.create_document(document)

    updated_input = replace(
        document,
        filename="forests.pdf",
        updated_at=datetime.now(timezone.utc),
    )

    result = repository.update_document(updated_input)
    fetched = repository.get_document_by_id(document.id)

    assert result == updated_input
    assert fetched == updated_input
    assert fetched.filename != document.filename
    assert fetched.updated_at != document.updated_at
    assert fetched.created_at == document.created_at
    assert fetched.id == document.id
    assert fetched.active_version_id == document.active_version_id


def test_document_updated_rejected(repository) :

    document = Document(filename="research.pdf")

    now = datetime.now(timezone.utc)

    document.filename = "forests.pdf"
    document.updated_at = now

    with pytest.raises(DocumentNotFoundError) :
        repository.update_document(document)

#deletion without any version in versions collection
def test_delete_document_without_versions(repository):

    document = Document(filename="research.pdf")
    repository.create_document(document)

    repository.delete_document(document.id)

    result = repository.get_document_by_id(document.id)

    assert result is None


#helper function to create database entry for documents and document versions
def create_version_for_test(
    repository,
    document: Document,
    content_id: uuid.UUID,
    make_active: bool = False
):
    connection = get_connection(repository.db_path)

    now = datetime.now(timezone.utc).isoformat()

    try:
        with connection:

            connection.execute(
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
                    str(content_id),
                    uuid.uuid4().hex * 2,
                    f"storage/{content_id}.pdf",
                    "uploaded",
                    None,
                    None,
                    now,
                    now
                )
            )

            version_id = uuid.uuid4()

            connection.execute(
                """
                INSERT INTO document_versions (
                    id,
                    document_id,
                    content_id,
                    created_at,
                    superseded_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    str(version_id),
                    str(document.id),
                    str(content_id),
                    now,
                    None
                )
            )

            if make_active:
                connection.execute(
                    """
                    UPDATE documents
                    SET active_version_id = ?
                    WHERE id = ?
                    """,
                    (str(version_id), str(document.id))
                )

            return version_id

    finally:
        connection.close()


# delete document entry with active version
def test_delete_document_with_active_version(repository):

    document = Document(filename="research.pdf")
    repository.create_document(document)

    content_id = uuid.uuid4()

    version_id = create_version_for_test(
        repository,
        document,
        content_id,
        make_active=True
    )

    repository.delete_document(document.id)

    connection = get_connection(repository.db_path)

    try:
        document_row = connection.execute(
            "SELECT * FROM documents WHERE id = ?",
            (str(document.id),)
        ).fetchone()

        version_row = connection.execute(
            "SELECT * FROM document_versions WHERE id = ?",
            (str(version_id),)
        ).fetchone()

        content_row = connection.execute(
            "SELECT * FROM document_contents WHERE id = ?",
            (str(content_id),)
        ).fetchone()

        assert document_row is None
        assert version_row is None
        assert content_row is not None

    finally:
        connection.close()


#delete a document with which other document shares the same content
def test_delete_document_preserves_shared_content(repository):

    document1 = Document(filename="research.pdf")
    document2 = Document(filename="research-copy.pdf")

    repository.create_document(document1)
    repository.create_document(document2)

    content_id = uuid.uuid4()

    # Create one shared content record and its first version.
    version1_id = create_version_for_test(
        repository,
        document1,
        content_id
    )

    # Create the second version referencing the SAME content.
    connection = get_connection(repository.db_path)

    try:
        with connection:
            version2_id = uuid.uuid4()

            connection.execute(
                """
                INSERT INTO document_versions (
                    id, document_id, content_id, created_at
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    str(version2_id),
                    str(document2.id),
                    str(content_id),
                    datetime.now(timezone.utc).isoformat()
                )
            )

    finally:
        connection.close()

    repository.delete_document(document1.id)

    connection = get_connection(repository.db_path)

    try:
        content = connection.execute(
            "SELECT * FROM document_contents WHERE id = ?",
            (str(content_id),)
        ).fetchone()

        version1 = connection.execute(
            "SELECT * FROM document_versions WHERE id = ?",
            (str(version1_id),)
        ).fetchone()

        version2 = connection.execute(
            "SELECT * FROM document_versions WHERE id = ?",
            (str(version2_id),)
        ).fetchone()

        assert content is not None
        assert version1 is None
        assert version2 is not None

    finally:
        connection.close()

#create fake trigger so that transaction does not execute successfully
def test_delete_document_rolls_back_on_failure(repository):

    document = Document(filename="research.pdf")
    repository.create_document(document)

    content_id = uuid.uuid4()

    version_id = create_version_for_test(
        repository,
        document,
        content_id,
        make_active=True
    )

    connection = get_connection(repository.db_path)

    try:
        connection.execute(
            """
            CREATE TRIGGER prevent_document_delete
            BEFORE DELETE ON documents
            BEGIN
                SELECT RAISE(ABORT, 'Deletion blocked');
            END;
            """
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(sqlite3.IntegrityError):
        repository.delete_document(document.id)

    fetched = repository.get_document_by_id(document.id)

    assert fetched is not None
    assert fetched.active_version_id == version_id




    

    









