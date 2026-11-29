from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import uuid
import pytest

from researchvault.models.document_version import DocumentVersion, DocumentVersionStatus, ProcessingStage


time = datetime.fromisoformat("2026-11-29T01:13:00+05:30")
doc_id = uuid.uuid4()

def generate_valid_sha256() -> str :
    text = "Hello World"
    sha256_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return str(sha256_hash)

def generate_valid_filepath(tmp_path) -> Path :
    file_path = tmp_path / "research.pdf"
    file_path.write_bytes(b"sample pdf content")
    return file_path




def test_valid_document_version_created(tmp_path):
    doc_version = DocumentVersion(
        document_id= doc_id,
        file_path=tmp_path / "research.pdf",
        content_hash= generate_valid_sha256(),
        status= DocumentVersionStatus.UPLOADED,
    )
    assert doc_version.document_id == doc_id 

def test_invalid_doc_id_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentVersion(
            document_id= 1234,
            file_path=tmp_path / "research.pdf",
            content_hash= generate_valid_sha256(),
        )
def test_invalid_filepath_rejected() :
    with pytest.raises(ValueError):
        DocumentVersion(
            document_id= doc_id,
            file_path= 123444,
            content_hash= generate_valid_sha256(),
        )
def test_empty_filepath_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentVersion(
            document_id= doc_id,
            file_path= Path(""),
            content_hash= generate_valid_sha256(),
        )

def test_invalid_hash_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentVersion(
            document_id= doc_id,
            file_path=tmp_path / "research.pdf",
            content_hash= 1234,
        )

def test_empty_hash_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentVersion(
            document_id= doc_id,
            file_path=tmp_path / "research.pdf",
            content_hash= "hashh",
        )

def test_timezone_normalized_to_utc(tmp_path):
    doc_version = DocumentVersion(
        document_id= doc_id,
        file_path=tmp_path / "research.pdf",
        content_hash= generate_valid_sha256(),
        created_at= time,
        updated_at= time,
    )
    
    dt_utc = time.astimezone(timezone.utc)

    assert doc_version.created_at.tzinfo == timezone.utc
    assert doc_version.created_at.utcoffset() == timedelta(0)
    assert doc_version.created_at.isoformat() == "2026-11-28T19:43:00+00:00"

    assert doc_version.updated_at.tzinfo == timezone.utc
    assert doc_version.updated_at.utcoffset() == timedelta(0)
    assert doc_version.updated_at.isoformat() == "2026-11-28T19:43:00+00:00"

    assert doc_version.updated_at == dt_utc
    assert doc_version.created_at == dt_utc


def test_invalid_date_formats_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentVersion(
        document_id= doc_id,
        file_path=tmp_path / "research.pdf",
        content_hash= generate_valid_sha256(),
        created_at= "13/02/1993",
        updated_at= "13/02/1993",
    )

def test_invalid_dates_rejected(tmp_path) :
    with pytest.raises(ValueError):
        DocumentVersion(
        document_id= doc_id,
        file_path=tmp_path / "research.pdf",
        content_hash= generate_valid_sha256(),
        created_at= datetime(2026, 11, 29, 10, 30, 0),
        updated_at= datetime(2026, 11, 29, 10, 30, 0),
    )
        
def test_invalid_status_rejected(tmp_path):
    with pytest.raises(ValueError) :
        DocumentVersion(
        document_id= doc_id,
        file_path=tmp_path / "research.pdf",
        content_hash= generate_valid_sha256(),
        status="sleeping"
    )

def test_invalid_processing_stage_rejected(tmp_path):
    with pytest.raises(ValueError) :
        DocumentVersion(
        document_id= doc_id,
        file_path= tmp_path / "research.pdf",
        content_hash= generate_valid_sha256(),
        status= DocumentVersionStatus.PROCESSING,
        processing_stage= "eating"
    )
        
# def test_invalid_processing_stage_rejected_during_upload():
#     with pytest.raises(ValueError) :
#         DocumentVersion(
#         document_id= doc_id,
#         file_path=tmp_path / "research.pdf",
#         content_hash= generate_valid_sha256(),
#         status= DocumentVersionStatus.UPLOADED,
#         processing_stage= ProcessingStage.CHUNKING,
#     )

        
# def test_invalid_processing_stage_rejected_during_faliure():
#     with pytest.raises(ValueError) :
#         DocumentVersion(
#         document_id= doc_id,
#         file_path=tmp_path / "research.pdf",
#         content_hash= generate_valid_sha256(),
#         status= DocumentVersionStatus.FAILED,
#         error_message= "Error creating embedding"
#     )

# def test_empty_error_rejected_during_faliure():
#     with pytest.raises(ValueError) :
#         DocumentVersion(
#         document_id= doc_id,
#         file_path=tmp_path / "research.pdf",
#         content_hash= generate_valid_sha256(),
#         status= DocumentVersionStatus.FAILED,
#         processing_stage= ProcessingStage.CHUNKING,
#         error_message= ""
#     ) 

# def test_error_rejected_during_nonfailure():
#     with pytest.raises(ValueError) :
#         DocumentVersion(
#         document_id= doc_id,
#         file_path=tmp_path / "research.pdf",
#         content_hash= generate_valid_sha256(),
#         status= DocumentVersionStatus.READY,
#         error_message= "Error creating embedding"
#     ) 

@pytest.mark.parametrize(
    "status, stage, error_message, should_pass",
    [
        # UPLOADED
        (DocumentVersionStatus.UPLOADED, None, None, True),
        (DocumentVersionStatus.UPLOADED, ProcessingStage.EXTRACTION, None, False),

        # PROCESSING
        (DocumentVersionStatus.PROCESSING, ProcessingStage.EXTRACTION, None, True),
        (DocumentVersionStatus.PROCESSING, None, None, False),

        # READY
        (DocumentVersionStatus.READY, None, None, True),
        (DocumentVersionStatus.READY, ProcessingStage.EXTRACTION, None, False),

        # FAILED
        (DocumentVersionStatus.FAILED, ProcessingStage.EXTRACTION, "Extraction failed", True),
        (DocumentVersionStatus.FAILED, None, "Extraction failed", False),

        # SUPERSEDED
        (DocumentVersionStatus.SUPERSEDED, None, None, True),
        (DocumentVersionStatus.SUPERSEDED, ProcessingStage.EXTRACTION, None, False),
    ],
)

def test_status_stage_combinations(
    status, stage, error_message, should_pass, tmp_path
):
    if should_pass:
        version = DocumentVersion(
            document_id=doc_id,
            file_path=tmp_path / "research.pdf",
            content_hash=generate_valid_sha256(),
            status=status,
            processing_stage=stage,
            error_message=error_message,
        )

        assert version.status == status
        assert version.processing_stage == stage

    else:
        with pytest.raises(ValueError):
            DocumentVersion(
                document_id=doc_id,
                file_path=tmp_path / "research.pdf",
                content_hash=generate_valid_sha256(),
                status=status,
                processing_stage=stage,
                error_message=error_message,
            )











