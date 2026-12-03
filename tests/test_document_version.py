from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import uuid
import pytest

from researchvault.models.document_version import DocumentVersion


time = datetime.fromisoformat("2026-11-29T01:13:00+05:30")
doc_id = uuid.uuid4()
content_id = uuid.uuid4()

def test_valid_document_version_created():
    doc_version = DocumentVersion(
        document_id= doc_id,
        content_id= content_id
    )
    assert doc_version.document_id == doc_id 
    assert doc_version.content_id == content_id
    assert doc_version.superseded_at is None

def test_invalid_doc_id_rejected() :
    with pytest.raises(ValueError):
        DocumentVersion(
            document_id= 1234,
            content_id= content_id
        )

def test_invalid_content_id_rejected() :
    with pytest.raises(ValueError):
        DocumentVersion(
            document_id= doc_id,
            content_id= 1234
        )

def test_timezone_normalized_to_utc():
    doc_version = DocumentVersion(
        document_id= doc_id,
        content_id= content_id,
        created_at= time,
        superseded_at = time,
    )
    
    dt_utc = time.astimezone(timezone.utc)

    assert doc_version.created_at.tzinfo == timezone.utc
    assert doc_version.created_at.utcoffset() == timedelta(0)
    assert doc_version.created_at.isoformat() == "2026-11-28T19:43:00+00:00"

    assert doc_version.superseded_at.tzinfo == timezone.utc
    assert doc_version.superseded_at.utcoffset() == timedelta(0)
    assert doc_version.superseded_at.isoformat() == "2026-11-28T19:43:00+00:00"

    assert doc_version.superseded_at == dt_utc
    assert doc_version.created_at == dt_utc


def test_invalid_date_formats_rejected() :
    with pytest.raises(ValueError):
        DocumentVersion(
        document_id= doc_id,
        content_id= content_id,
        created_at= "13/02/1993",
        superseded_at= "13/02/1993",
    )

def test_invalid_dates_rejected() :
    with pytest.raises(ValueError):
        DocumentVersion(
        document_id= doc_id,
        content_id= content_id,
        created_at= datetime(2026, 11, 29, 10, 30, 0),
        superseded_at= datetime(2026, 11, 29, 10, 30, 0),
    )
        
#superseded date checks : 


def test_invalid_superseded_at_rejected():
    with pytest.raises(ValueError):
        DocumentVersion(
            document_id=doc_id,
            content_id=content_id,
            superseded_at=datetime(2026, 11, 29, 10, 30, 0),
        )


def test_invalid_superseded_at_type_rejected():
    with pytest.raises(ValueError):
        DocumentVersion(
            document_id=doc_id,
            content_id=content_id,
            superseded_at="13/02/1993",
        )
    