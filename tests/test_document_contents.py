from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import uuid
import pytest

from researchvault.models.document_contents import DocumentContent, ContentStatus, ProcessingStage


time = datetime.fromisoformat("2026-11-29T01:13:00+05:30")
content_id = uuid.uuid4()
content = b"sample pdf content"

#helper functions
def generate_valid_sha256() -> str :
    sha256_hash = hashlib.sha256(content).hexdigest()
    return str(sha256_hash)

def get_cas_path(tmp_path: Path, sharded: bool = True) -> Path:
    
    """
    Generates a content-addressed file path inside tmp_path using SHA-256.
    
    Args:
        tmp_path: The base temporary directory (e.g., pytest's tmp_path fixture).
        sharded: If True, nests the file under a 2-character prefix directory.
    """
    digest = hashlib.sha256(content).hexdigest()
    
    if sharded:
        return tmp_path / digest[:2] / digest[2:]
    return tmp_path / digest


#test functions : 
def test_valid_document_content_created(tmp_path):
    content_uuid = uuid.uuid4()
    content_record = DocumentContent(
        id= content_uuid,
        storage_path=get_cas_path(tmp_path),
        content_hash= generate_valid_sha256(),
    )
    assert content_record.id == content_uuid 

def test_invalid_id_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentContent(
            id= 1234,
            storage_path=get_cas_path(tmp_path),
            content_hash= generate_valid_sha256(),
        )

def test_invalid_filepath_rejected() :
    with pytest.raises(ValueError):
        DocumentContent(
            id= uuid.uuid4(),
            storage_path= 123444,
            content_hash= generate_valid_sha256(),
        )
def test_empty_filepath_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentContent(
            id= uuid.uuid4(),
            storage_path= Path(""),
            content_hash= generate_valid_sha256(),
        )

def test_invalid_hash_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentContent(
            id= uuid.uuid4(),
            storage_path=get_cas_path(tmp_path),
            content_hash= 1234,
        )

def test_empty_hash_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentContent(
            id= uuid.uuid4(),
            storage_path=get_cas_path(tmp_path),
            content_hash= "      ",
        )

def test_timezone_normalized_to_utc(tmp_path):
    content_record = DocumentContent(
        id= uuid.uuid4(),
        storage_path=get_cas_path(tmp_path),
        content_hash= generate_valid_sha256(),
        created_at= time,
        updated_at= time,
    )
    
    dt_utc = time.astimezone(timezone.utc)

    assert content_record.created_at.tzinfo == timezone.utc
    assert content_record.created_at.utcoffset() == timedelta(0)
    assert content_record.created_at.isoformat() == "2026-11-28T19:43:00+00:00"

    assert content_record.updated_at.tzinfo == timezone.utc
    assert content_record.updated_at.utcoffset() == timedelta(0)
    assert content_record.updated_at.isoformat() == "2026-11-28T19:43:00+00:00"

    assert content_record.updated_at == dt_utc
    assert content_record.created_at == dt_utc


def test_invalid_date_formats_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentContent(
        id= uuid.uuid4(),
        storage_path=get_cas_path(tmp_path),
        content_hash= generate_valid_sha256(),
        created_at= "13/02/1993",
        updated_at= "13/02/1993",
    )

def test_invalid_dates_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentContent(
        id= uuid.uuid4(),
        storage_path=get_cas_path(tmp_path),
        content_hash= generate_valid_sha256(),
        created_at= datetime(2026, 11, 29, 10, 30, 0),
        updated_at= datetime(2026, 11, 29, 10, 30, 0),
    )
        
def test_invalid_status_rejected(tmp_path):
    with pytest.raises(ValueError) :
        DocumentContent(
        id= uuid.uuid4(),
        storage_path=get_cas_path(tmp_path),
        content_hash= generate_valid_sha256(),
        status="sleeping"
    )

def test_invalid_processing_stage_rejected(tmp_path):
    with pytest.raises(ValueError) :
        DocumentContent(
        id= uuid.uuid4(),
        storage_path= get_cas_path(tmp_path),
        content_hash= generate_valid_sha256(),
        status= ContentStatus.PROCESSING,
        processing_stage= "eating"
    )
        
def test_failed_status_requires_error_message(tmp_path):
    with pytest.raises(ValueError):
        DocumentContent(
            id=uuid.uuid4(),
            storage_path=get_cas_path(tmp_path),
            content_hash=generate_valid_sha256(),
            status=ContentStatus.FAILED,
            processing_stage=ProcessingStage.EXTRACTION,
            error_message=None,
        )


def test_non_failed_status_rejects_error_message(tmp_path):
    with pytest.raises(ValueError):
        DocumentContent(
            id=uuid.uuid4(),
            storage_path=get_cas_path(tmp_path),
            content_hash=generate_valid_sha256(),
            status=ContentStatus.PROCESSING,
            processing_stage=ProcessingStage.EXTRACTION,
            error_message="Unexpected error",
    )

     

@pytest.mark.parametrize(
    "status, stage, error_message, should_pass",
    [
        # UPLOADED
        (ContentStatus.UPLOADED, None, None, True),
        (ContentStatus.UPLOADED, ProcessingStage.EXTRACTION, None, False),

        # PROCESSING
        (ContentStatus.PROCESSING, ProcessingStage.EXTRACTION, None, True),
        (ContentStatus.PROCESSING, None, None, False),

        # READY
        (ContentStatus.READY, None, None, True),
        (ContentStatus.READY, ProcessingStage.EXTRACTION, None, False),

        # FAILED
        (ContentStatus.FAILED, ProcessingStage.EXTRACTION, "Extraction failed", True),
        (ContentStatus.FAILED, None, "Extraction failed", False),

    ],
)

def test_status_stage_combinations(
    status, stage, error_message, should_pass, tmp_path
):
    if should_pass:
        content_record = DocumentContent(
            id=content_id,
            storage_path=get_cas_path(tmp_path),
            content_hash=generate_valid_sha256(),
            status=status,
            processing_stage=stage,
            error_message=error_message,
        )

        assert content_record.status == status
        assert content_record.processing_stage == stage

    else:
        with pytest.raises(ValueError):
            DocumentContent(
                id=content_id,
                storage_path=get_cas_path(tmp_path),
                content_hash=generate_valid_sha256(),
                status=status,
                processing_stage=stage,
                error_message=error_message,
            )











