"""Repositories accept an optional caller-owned connection.

When a connection is supplied the repositories must reuse it, must not close
it, and must leave commit/rollback to the caller.
"""
from dataclasses import dataclass
from pathlib import Path
import sqlite3
import uuid

import pytest

from researchvault.database.connection import get_connection, initialize_database
from researchvault.models.document import Document
from researchvault.models.document_contents import ContentStatus, DocumentContent
from researchvault.models.document_version import DocumentVersion
from researchvault.models.exceptions import (
    ContentNotFoundError,
    DocumentNotFoundError,
    DocumentVersionNotFoundError,
)
from researchvault.repositories.document_content_repository import DocumentContentRepository
from researchvault.repositories.document_repository import DocumentRepository
from researchvault.repositories.document_version_repository import DocumentVersionRepository


def make_content() -> DocumentContent:
    content_hash = uuid.uuid4().hex * 2
    return DocumentContent(
        content_hash=content_hash,
        storage_path=Path(f"storage/{content_hash}.pdf"),  # storage_path is UNIQUE
    )


def count(connection: sqlite3.Connection, table: str, row_id) -> int:
    return connection.execute(
        f"SELECT COUNT(*) FROM {table} WHERE id = ?", (str(row_id),)
    ).fetchone()[0]


@dataclass
class Seed:
    """Committed rows (written through owned connections) plus the repositories."""
    documents: DocumentRepository
    versions: DocumentVersionRepository
    contents: DocumentContentRepository
    document: Document
    spare_document: Document  # has no versions, safe to delete
    content: DocumentContent
    version: DocumentVersion


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    initialize_database(path)
    return path


@pytest.fixture
def seed(db_path):
    documents = DocumentRepository(db_path)
    versions = DocumentVersionRepository(db_path)
    contents = DocumentContentRepository(db_path)

    document = documents.create_document(Document(filename="research.pdf"))
    spare_document = documents.create_document(Document(filename="spare.pdf"))
    content, _ = contents.create_content(make_content())
    version = versions.create_version(
        DocumentVersion(document_id=document.id, content_id=content.id)
    )
    return Seed(documents, versions, contents, document, spare_document, content, version)


@pytest.fixture
def conn(db_path, seed):
    """The caller-owned connection under test."""
    connection = get_connection(db_path)
    yield connection
    connection.close()


@pytest.fixture
def observer(db_path, seed):
    """An independent connection, used to see what has actually been committed."""
    connection = get_connection(db_path)
    yield connection
    connection.close()


def assert_open(connection: sqlite3.Connection) -> None:
    # Using a closed connection raises sqlite3.ProgrammingError.
    assert connection.execute("SELECT 1").fetchone()[0] == 1


# (id, is_write, call). Every public repository method appears exactly once.
CASES = [
    ("document.create", True,
     lambda s, c: s.documents.create_document(Document(filename="new.pdf"), connection=c)),
    ("document.get_by_id", False,
     lambda s, c: s.documents.get_document_by_id(s.document.id, connection=c)),
    ("document.get_all", False,
     lambda s, c: s.documents.get_all_documents(connection=c)),
    ("document.update", True,
     lambda s, c: s.documents.update_document(s.document, connection=c)),
    ("document.delete", True,
     lambda s, c: s.documents.delete_document(s.spare_document.id, connection=c)),

    ("version.create", True,
     lambda s, c: s.versions.create_version(
         DocumentVersion(document_id=s.document.id, content_id=s.content.id), connection=c)),
    ("version.get_by_id", False,
     lambda s, c: s.versions.get_version_by_id(s.version.id, connection=c)),
    ("version.get_by_document_id", False,
     lambda s, c: s.versions.get_versions_by_document_id(s.document.id, connection=c)),
    ("version.get_by_content_id", False,
     lambda s, c: s.versions.get_versions_by_content_id(s.content.id, connection=c)),
    ("version.supersede", True,
     lambda s, c: s.versions.supersede_version(s.version.id, connection=c)),

    ("content.create", True,
     lambda s, c: s.contents.create_content(make_content(), connection=c)),
    ("content.get_by_id", False,
     lambda s, c: s.contents.get_content_by_id(s.content.id, connection=c)),
    ("content.get_by_hash", False,
     lambda s, c: s.contents.get_content_by_hash(s.content.content_hash, connection=c)),
    ("content.update_status", True,
     lambda s, c: s.contents.update_content_status(
         s.content.id, ContentStatus.READY, connection=c)),
]

# Calls that fail inside the repository (not-found / integrity errors).
FAILING_CASES = [
    ("document.update_missing", DocumentNotFoundError,
     lambda s, c: s.documents.update_document(Document(filename="ghost.pdf"), connection=c)),
    ("document.delete_missing", DocumentNotFoundError,
     lambda s, c: s.documents.delete_document(uuid.uuid4(), connection=c)),
    ("version.supersede_missing", DocumentVersionNotFoundError,
     lambda s, c: s.versions.supersede_version(uuid.uuid4(), connection=c)),
    ("version.create_bad_fk", sqlite3.IntegrityError,
     lambda s, c: s.versions.create_version(
         DocumentVersion(document_id=uuid.uuid4(), content_id=uuid.uuid4()), connection=c)),
    ("content.update_status_missing", ContentNotFoundError,
     lambda s, c: s.contents.update_content_status(
         uuid.uuid4(), ContentStatus.READY, connection=c)),
]

case_params = [pytest.param(call, id=case_id) for case_id, _, call in CASES]
write_params = [pytest.param(call, id=case_id) for case_id, is_write, call in CASES if is_write]
failing_params = [pytest.param(exc, call, id=case_id) for case_id, exc, call in FAILING_CASES]


# --------------------------------------------------------------------------
# Supplied connections are reused
# --------------------------------------------------------------------------

@pytest.mark.parametrize("call", case_params)
def test_supplied_connection_is_reused(call, seed, conn, monkeypatch):
    # If a repository tried to open its own connection, this would blow up.
    def fail(*args, **kwargs):
        raise AssertionError("repository opened its own connection")

    monkeypatch.setattr("researchvault.database.connection.get_connection", fail)

    call(seed, conn)


def test_writes_are_visible_on_supplied_connection_only_until_commit(seed, conn, observer):
    new_doc = Document(filename="uncommitted.pdf")
    seed.documents.create_document(new_doc, connection=conn)

    # Same connection sees its own uncommitted write through the repository...
    assert seed.documents.get_document_by_id(new_doc.id, connection=conn) is not None
    # ...a different connection does not, so the repository didn't commit.
    assert count(observer, "documents", new_doc.id) == 0

    conn.commit()
    assert count(observer, "documents", new_doc.id) == 1


@pytest.mark.parametrize("call", write_params)
def test_writes_leave_transaction_open_for_caller(call, seed, conn):
    call(seed, conn)
    assert conn.in_transaction  # repository did not commit


# --------------------------------------------------------------------------
# Caller-owned connections are never closed
# --------------------------------------------------------------------------

@pytest.mark.parametrize("call", case_params)
def test_supplied_connection_not_closed_after_success(call, seed, conn):
    call(seed, conn)
    assert_open(conn)


@pytest.mark.parametrize("exc, call", failing_params)
def test_supplied_connection_not_closed_after_error(exc, call, seed, conn):
    with pytest.raises(exc):
        call(seed, conn)
    assert_open(conn)


def test_connection_is_still_usable_by_other_repositories_after_error(seed, conn):
    with pytest.raises(DocumentNotFoundError):
        seed.documents.delete_document(uuid.uuid4(), connection=conn)

    assert seed.versions.get_version_by_id(seed.version.id, connection=conn) is not None


def test_omitted_connection_still_commits_and_closes_own(seed, db_path, observer):
    # Regression guard for the default path.
    new_doc = Document(filename="owned.pdf")
    seed.documents.create_document(new_doc)
    assert count(observer, "documents", new_doc.id) == 1


# --------------------------------------------------------------------------
# Exceptions roll back the outer transaction
# --------------------------------------------------------------------------

def test_caller_exception_rolls_back_all_repository_writes(seed, conn, observer):
    document = Document(filename="rolled-back.pdf")
    content = make_content()
    version = DocumentVersion(document_id=document.id, content_id=content.id)

    with pytest.raises(RuntimeError, match="boom"):
        with conn:
            seed.documents.create_document(document, connection=conn)
            seed.contents.create_content(content, connection=conn)
            seed.versions.create_version(version, connection=conn)
            assert conn.in_transaction
            raise RuntimeError("boom")

    assert_open(conn)
    assert count(observer, "documents", document.id) == 0
    assert count(observer, "document_contents", content.id) == 0
    assert count(observer, "document_versions", version.id) == 0
    assert count(conn, "documents", document.id) == 0


@pytest.mark.parametrize("exc, call", failing_params)
def test_repository_error_rolls_back_earlier_writes_in_outer_transaction(
    exc, call, seed, conn, observer
):
    document = Document(filename="rolled-back.pdf")

    with pytest.raises(exc):
        with conn:
            seed.documents.create_document(document, connection=conn)
            call(seed, conn)

    assert_open(conn)
    assert count(observer, "documents", document.id) == 0
    assert count(conn, "documents", document.id) == 0


def test_outer_transaction_commits_all_repository_writes_together(seed, conn, observer):
    document = Document(filename="committed.pdf")
    content = make_content()
    version = DocumentVersion(document_id=document.id, content_id=content.id)

    with conn:
        seed.documents.create_document(document, connection=conn)
        seed.contents.create_content(content, connection=conn)
        seed.versions.create_version(version, connection=conn)
        # Nothing is visible to others until the outer transaction commits.
        assert count(observer, "document_versions", version.id) == 0

    assert_open(conn)
    assert count(observer, "documents", document.id) == 1
    assert count(observer, "document_contents", content.id) == 1
    assert count(observer, "document_versions", version.id) == 1
