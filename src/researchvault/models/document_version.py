#https://chatgpt.com/s/t_6b0c45b7ae8c8191b69dedb148e41bd8

from dataclasses import field, dataclass
from datetime import datetime, timezone
from pathlib import Path
import uuid
from enum import StrEnum
import re

SHA256_PATTERN = re.compile(r"^[a-fA-F0-9]{64}$")

class ProcessingStage(StrEnum) :
    EXTRACTION = "extraction"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    INDEXING = "indexing"

class DocumentVersionStatus(StrEnum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    SUPERSEDED = "superseded"

def utc_now() -> datetime :
    return datetime.now(timezone.utc)

def is_valid_sha256(hash_str: str) -> bool:
    if not isinstance(hash_str, str):
        return False
    return bool(SHA256_PATTERN.fullmatch(hash_str))

def is_valid_datetime(dt : datetime) -> bool : 
    if not isinstance(dt, datetime):
        return False
    if dt.tzinfo is None or dt.utcoffset() is None : 
        return False
    return True

def is_valid_error_message(msg : str | None) -> bool :
    if msg == None : return False
    if not isinstance(msg, str):
            return False
    if not msg.strip() :
        return False
    return True

def is_processing_stage_valid(stage : ProcessingStage | None) -> bool :
    if stage == None : 
        return False
    if not isinstance(stage ,ProcessingStage) : 
        return False
    return True


@dataclass
class DocumentVersion :
    document_id : uuid.UUID
    file_path : Path
    content_hash : str
    id : uuid.UUID = field(default_factory= uuid.uuid4)
    status : DocumentVersionStatus = DocumentVersionStatus.UPLOADED
    processing_stage : ProcessingStage | None = None
    
    error_message : str | None = None
    created_at : datetime = field(default_factory= utc_now)
    updated_at : datetime = field(default_factory= utc_now)

    def __post_init__(self) -> None:
        if not isinstance(self.document_id, uuid.UUID):
            raise ValueError("document id must be a valid UUID")
        
        if not isinstance(self.id, uuid.UUID):
            raise ValueError("Invalid document version id")

        if not isinstance(self.file_path, Path) :
            raise ValueError("Invalid file path format")
        
        if self.file_path == Path(".") :
            raise ValueError("File path cannot be empty")
        
        #hash validity
        if not is_valid_sha256(self.content_hash) :
            raise ValueError("Invalid content hash method")
        
        #time-zone aware times
        if not is_valid_datetime(self.created_at) :
            raise ValueError("Naive created_at datetime is not allowed; must be timezone-aware.")
        if not is_valid_datetime(self.updated_at) :
            raise ValueError("Naive updated_at datetime is not allowed; must be timezone-aware.")
        
        #normalize received time to utc : user may send local timezone
        self.created_at = self.created_at.astimezone(timezone.utc)
        self.updated_at = self.updated_at.astimezone(timezone.utc)
        
        
        #processing status invariant checks
        if not isinstance(self.status, DocumentVersionStatus) :
            raise ValueError("Document status must contain any one of the enum types") 
        
        
        if (self.status == DocumentVersionStatus.UPLOADED or 
            self.status == DocumentVersionStatus.READY 
            or self.status == DocumentVersionStatus.SUPERSEDED
            ) and self.processing_stage is not None :
            raise ValueError("Invalid processing stage status")
        
        if (self.status == DocumentVersionStatus.PROCESSING
            or self.status == DocumentVersionStatus.FAILED
            ) and not is_processing_stage_valid(self.processing_stage) :
            raise ValueError("Processing stage must have any one of the statuses")
        
        
        #error message invariant checks :
        
        
        if self.status == DocumentVersionStatus.FAILED and not is_valid_error_message(self.error_message) :
            raise ValueError("Error message cannot be empty with a failing system")
        
        if self.status != DocumentVersionStatus.FAILED and self.error_message != None :
            raise ValueError("Error message should be empty with a non-failing system")
        



    