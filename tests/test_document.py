from datetime import datetime, timedelta, timezone
import uuid
import pytest

from researchvault.models.document import Document

time = datetime.fromisoformat("2026-11-29T01:13:00+05:30")

def test_valid_document_entry_created() :
    doc_id = uuid.uuid4()
    doc = Document(
        id = doc_id,
        filename="The Stranger",
        created_at= time,
        updated_at= time,
    )
    assert doc.id == doc_id
    assert doc.filename == "The Stranger"
    # assert doc.created_at == time
    # assert doc.updated_at == time
    assert doc.created_at == time.astimezone(timezone.utc)
    assert doc.updated_at == time.astimezone(timezone.utc)

def test_empty_filename_rejected():
    with pytest.raises(ValueError):
        Document(
            id = uuid.uuid4(),
            filename= "   ",
            created_at= time,
            updated_at= time,

        )
def test_incorrect_filename_rejected():
    with pytest.raises(ValueError):
        Document(
            id = uuid.uuid4(),
            filename= 12345,
            created_at= time,
            updated_at= time,

        )

def test_invalid_document_id_rejected() :
    with pytest.raises(ValueError):
        Document(
            id = "random-string",
            filename= "The Stranger",
            created_at= time,
            updated_at= time,
        )

def test_timezone_normalized_to_utc():
    doc = Document(
            id = uuid.uuid4(),
            filename= "The Stranger",
            created_at= time,
            updated_at= time,
        )
    
    dt_utc = time.astimezone(timezone.utc)

    assert doc.created_at.tzinfo == timezone.utc
    assert doc.created_at.utcoffset() == timedelta(0)
    assert doc.created_at.isoformat() == "2026-11-28T19:43:00+00:00"

    assert doc.updated_at.tzinfo == timezone.utc
    assert doc.updated_at.utcoffset() == timedelta(0)
    assert doc.updated_at.isoformat() == "2026-11-28T19:43:00+00:00"

    # assert time == dt_utc
    assert doc.created_at == dt_utc
    assert doc.updated_at == dt_utc


def test_invalid_date_formats_rejected() :
    with pytest.raises(ValueError):
        Document(
            id = uuid.uuid4(),
            filename= "The Stranger",
            created_at= "13/02/1993",
            updated_at= "13/02/1993",
        )

def test_invalid_date_rejected() :
    with pytest.raises(ValueError):
        Document(
            id = uuid.uuid4(),
            filename= "The Stranger",
            created_at= datetime(2026, 11, 29, 10, 30, 0),
            updated_at= datetime(2026, 11, 29, 10, 30, 0),
        )

def test_invalid_active_version_id_rejected():
    with pytest.raises(ValueError):
        Document(
            id = uuid.uuid4(),
            filename= "The Stranger",
            created_at= datetime.now(timezone.utc),
            updated_at= datetime.now(timezone.utc),
            active_version_id= "random-string"
        )



    

