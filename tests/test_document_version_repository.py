from datetime import datetime, timedelta, timezone
import time

from pathlib import Path
import sqlite3
import uuid
import pytest

from researchvault.database.connection import initialize_database
from researchvault.models.document import Document
from researchvault.models.document_contents import DocumentContent
from researchvault.models.document_version import DocumentVersion
from researchvault.models.exceptions import DocumentVersionNotFoundError
from researchvault.repositories.document_content_repository import DocumentContentRepository
from researchvault.repositories.document_repository import DocumentRepository
from researchvault.repositories.document_version_repository import DocumentVersionRepository


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "test.db"
    initialize_database(path)
    return path


@pytest.fixture
def repository(db_path):
    return DocumentVersionRepository(db_path)


@pytest.fixture
def document_repo(db_path):
    return DocumentRepository(db_path)


@pytest.fixture
def content_repo(db_path):
    return DocumentContentRepository(db_path)


def make_content(
    content_hash=None,
    storage_path=None
):
    return DocumentContent(
        content_hash=content_hash or uuid.uuid4().hex * 2,
        storage_path=storage_path or Path("storage/research.pdf")
    )


def test_create_version(repository, document_repo, content_repo ) :

   document = Document(filename="research.pdf")

   result_doc= document_repo.create_document(document)

   content = make_content()
   content_repo.create_content(content)

   result_content = content_repo.get_content_by_id(content.id)

   version = DocumentVersion(
       document_id= result_doc.id,
       content_id= result_content.id,
   )

   result = repository.create_version(version)

   assert result.id == version.id
   assert result.document_id == result_doc.id
   assert result.content_id == result_content.id
   assert result.created_at is not None
   assert result.superseded_at is None 


def test_nonexistent_document_rejected(repository, content_repo ) :

   content = make_content()
   content_repo.create_content(content)
   result_content = content_repo.get_content_by_id(content.id)

   version = DocumentVersion(
       document_id= uuid.uuid4(),
       content_id= result_content.id,
   )

   with pytest.raises(sqlite3.IntegrityError) :
       repository.create_version(version)


def test_nonexistent_content_rejected(repository, document_repo ) :
   
   document = Document(filename="research.pdf")

   result_doc= document_repo.create_document(document)

   version = DocumentVersion(
       document_id= result_doc.id,
       content_id= uuid.uuid4()
   )

   with pytest.raises(sqlite3.IntegrityError) :
       repository.create_version(version)
       


def test_fetch_version(repository, document_repo, content_repo ) :

   document = Document(filename="research.pdf")

   result_doc= document_repo.create_document(document)

   content = make_content()
   content_repo.create_content(content)

   result_content = content_repo.get_content_by_id(content.id)

   version = DocumentVersion(
       document_id= result_doc.id,
       content_id= result_content.id,
   )

   result = repository.create_version(version)

   fetched = repository.get_version_by_id(version.id)

#    assert fetched is None

   assert result == fetched 
   assert result.id == fetched.id
   assert result.document_id == fetched.document_id
   assert result.content_id == fetched.content_id
   assert result.created_at is not None
   assert result.superseded_at is None 

def test_fetch_nonexistent_version(repository) :

   version = DocumentVersion(
       document_id= uuid.uuid4(),
       content_id= uuid.uuid4(),
   )

   fetched = repository.get_version_by_id(version.id)

   assert fetched is None

def test_multiple_versions_with_same_content(repository, document_repo, content_repo ):
   document1 = Document(filename="research.pdf")
   document2 = Document(filename="test.pdf")

   result_doc1= document_repo.create_document(document1)
   result_doc2= document_repo.create_document(document2)

   content = make_content()
   content_repo.create_content(content)

   result_content = content_repo.get_content_by_id(content.id)

   version1 = DocumentVersion(
       document_id= result_doc1.id,
       content_id= result_content.id,
   )
   version2 = DocumentVersion(
       document_id= result_doc2.id,
       content_id= result_content.id,
   )

   result1 = repository.create_version(version1)
   result2 = repository.create_version(version2)

   assert result1.content_id == result2.content_id
   assert result1.id != result2.id
   assert result1.document_id != result2.document_id


def test_version_superseded(repository, document_repo, content_repo):
    document = Document(filename="research.pdf")

    result_doc= document_repo.create_document(document)

    content = make_content()
    content_repo.create_content(content)

    result_content = content_repo.get_content_by_id(content.id)

    version = DocumentVersion(
        document_id= result_doc.id,
        content_id= result_content.id,
    )

    result = repository.create_version(version)

    assert result.superseded_at is None 

    updated = repository.supersede_version(version.id)
    fetched = repository.get_version_by_id(version.id)

    assert updated.superseded_at is not None 
    assert fetched.superseded_at == updated.superseded_at

def test_nonexistent_version_superseded_rejected(repository):

    with pytest.raises(DocumentVersionNotFoundError) :

        updated = repository.supersede_version(uuid.uuid4())

def test_version_superseded_idempotency(repository, document_repo, content_repo):
    document = Document(filename="research.pdf")

    result_doc= document_repo.create_document(document)

    content = make_content()
    content_repo.create_content(content)

    result_content = content_repo.get_content_by_id(content.id)

    version = DocumentVersion(
        document_id= result_doc.id,
        content_id= result_content.id,
    )

    result = repository.create_version(version)

    assert result.superseded_at is None 

    update1 = repository.supersede_version(version.id)

    assert update1.superseded_at is not None 

    supersede_time = update1.superseded_at

    update2 = repository.supersede_version(version.id)

    assert update2.superseded_at == supersede_time



def test_duplicate_version_rejected(repository, document_repo, content_repo):

   document = Document(filename="research.pdf")

   result_doc= document_repo.create_document(document)

   content = make_content()
   content_repo.create_content(content)

   result_content = content_repo.get_content_by_id(content.id)

   version = DocumentVersion(
       document_id= result_doc.id,
       content_id= result_content.id,
   )

   result = repository.create_version(version)

   with pytest.raises(sqlite3.IntegrityError):
       repository.create_version(version)

   document_versions = repository.get_versions_by_document_id(version.document_id)

   assert len(document_versions) == 1


def test_empty_versions_returned(repository) :

    document_versions = repository.get_versions_by_document_id(uuid.uuid4())

    assert len(document_versions) == 0

def test_multiple_versions_fetched(repository, document_repo, content_repo):
   document1 = Document(filename="research.pdf")

   result_doc1= document_repo.create_document(document1)

   content1 = make_content()
   content_repo.create_content(content1)

   content2 = make_content(storage_path= Path("storage/test.pdf"))
   content_repo.create_content(content2)

   result_content1 = content_repo.get_content_by_id(content1.id)
   result_content2 = content_repo.get_content_by_id(content2.id)

   t1 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
   t2 = t1 + timedelta(seconds=10)

   version1 = DocumentVersion(
       document_id= result_doc1.id,
       content_id= result_content1.id,
       created_at= t1
   )
   result1 = repository.create_version(version1)
   version2 = DocumentVersion(
       document_id= result_doc1.id,
       content_id= result_content2.id,
       created_at= t2
   )
   result2 = repository.create_version(version2)

   document_versions = repository.get_versions_by_document_id(result_doc1.id)

   assert len(document_versions) == 2

   assert document_versions[0].id == version1.id
   assert document_versions[1].id == version2.id
   assert document_versions[0].created_at < document_versions[1].created_at
   assert document_versions[0].content_id != document_versions[1].content_id
   assert document_versions[0].document_id == document_versions[1].document_id



def test_get_versions_by_content_id_empty(repository):
    content_id = uuid.uuid4()

    versions = repository.get_versions_by_content_id(content_id)

    assert versions == []


def test_get_versions_by_content_id_across_documents(
    repository, document_repo, content_repo
):
    document1 = document_repo.create_document(
        Document(filename="research.pdf")
    )
    document2 = document_repo.create_document(
        Document(filename="research-copy.pdf")
    )

    content = make_content()
    content_repo.create_content(content)

    version1 = DocumentVersion(
        document_id=document1.id,
        content_id=content.id,
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)
    )

    version2 = DocumentVersion(
        document_id=document2.id,
        content_id=content.id,
        created_at=datetime(2026, 1, 2, tzinfo=timezone.utc)
    )

    repository.create_version(version1)
    repository.create_version(version2)

    versions = repository.get_versions_by_content_id(content.id)

    assert len(versions) == 2
    assert {version.id for version in versions} == {
        version1.id, version2.id
    }
    assert {version.document_id for version in versions} == {
        document1.id, document2.id
    }


def test_get_versions_by_content_id_chronological_order(
    repository, document_repo, content_repo
):
    document = document_repo.create_document(
        Document(filename="research.pdf")
    )

    content = make_content()
    content_repo.create_content(content)

    t1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 1, 2, tzinfo=timezone.utc)
    t3 = datetime(2026, 1, 3, tzinfo=timezone.utc)

    versions = [
        DocumentVersion(
            document_id=document.id,
            content_id=content.id,
            created_at=t
        )
        for t in (t3, t1, t2)
    ]

    # Insert deliberately out of chronological order.
    for version in versions:
        repository.create_version(version)

    fetched = repository.get_versions_by_content_id(content.id)

    assert [v.created_at for v in fetched] == [t1, t2, t3]


def test_get_versions_by_document_id_chronological_order(
    repository, document_repo, content_repo
):
    document = document_repo.create_document(
        Document(filename="research.pdf")
    )

    content1 = make_content()
    content2 = make_content(storage_path=Path("storage/second.pdf"))
    content3 = make_content(storage_path=Path("storage/third.pdf"))

    content_repo.create_content(content1)
    content_repo.create_content(content2)
    content_repo.create_content(content3)

    t1 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    t2 = datetime(2026, 1, 2, tzinfo=timezone.utc)
    t3 = datetime(2026, 1, 3, tzinfo=timezone.utc)

    versions = [
        DocumentVersion(document_id=document.id, content_id=content1.id, created_at=t3),
        DocumentVersion(document_id=document.id, content_id=content2.id, created_at=t1),
        DocumentVersion(document_id=document.id, content_id=content3.id, created_at=t2),
    ]

    for version in versions:
        repository.create_version(version)

    fetched = repository.get_versions_by_document_id(document.id)

    assert [v.created_at for v in fetched] == [t1, t2, t3]


def test_supersede_timestamp_persists_after_fetch(
    repository, document_repo, content_repo
):
    document = document_repo.create_document(
        Document(filename="research.pdf")
    )

    content = make_content()
    content_repo.create_content(content)

    version = DocumentVersion(
        document_id=document.id,
        content_id=content.id
    )

    repository.create_version(version)

    updated = repository.supersede_version(version.id)
    fetched = repository.get_version_by_id(version.id)

    assert updated.superseded_at is not None
    assert fetched is not None
    assert fetched.superseded_at == updated.superseded_at


def test_failed_version_insert_leaves_no_partial_record(
    repository, content_repo
):
    content = make_content()
    content_repo.create_content(content)

    version = DocumentVersion(
        document_id=uuid.uuid4(),
        content_id=content.id
    )

    with pytest.raises(sqlite3.IntegrityError):
        repository.create_version(version)

    assert repository.get_version_by_id(version.id) is None









       








   





    



