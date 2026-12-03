from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
import re
import uuid

class ContentStatus(StrEnum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"

class ProcessingStage(StrEnum) :
    EXTRACTION = "extraction"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    INDEXING = "indexing"

def utc_now() -> datetime :
    return datetime.now(timezone.utc)

def is_valid_sha256(hash_str: str) -> bool:
    SHA256_PATTERN = re.compile(r"^[a-fA-F0-9]{64}$")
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
class DocumentContent :
    #NOT NULL
    content_hash : str
    storage_path : Path
    status : ContentStatus = ContentStatus.UPLOADED
    id : uuid.UUID = field(default_factory= uuid.uuid4)
    #NULLABLE fields : 
    processing_stage : ProcessingStage | None = None
    error_message : str | None = None 

    #NOT NULL with default values
    created_at : datetime = field(default_factory= utc_now)
    updated_at : datetime = field(default_factory= utc_now)


    def __post_init__(self) -> None :

        if not isinstance(self.id, uuid.UUID) :
            raise ValueError("Invalid id format")

        if not isinstance(self.storage_path, Path) :
            raise ValueError("Invalid storage path format") 
        
        if self.storage_path == Path(".") :
            raise ValueError("Storage path cannot be empty")

        #hash validity
        if not is_valid_sha256(self.content_hash) :
            raise ValueError("Invalid content hash method")
        
        #datetime checks : 
         #time-zone aware times
        if not is_valid_datetime(self.created_at) :
            raise ValueError("Naive created_at datetime is not allowed; must be timezone-aware.")
        if not is_valid_datetime(self.updated_at) :
            raise ValueError("Naive updated_at datetime is not allowed; must be timezone-aware.")
        
        #normalize received time to utc : user may send local timezone
        self.created_at = self.created_at.astimezone(timezone.utc)
        self.updated_at = self.updated_at.astimezone(timezone.utc)
        
    
        #processing status invariant checks
        if not isinstance(self.status, ContentStatus) :
            raise ValueError("Document status must contain any one of the enum types") 
        
        
        if (self.status == ContentStatus.UPLOADED or 
            self.status == ContentStatus.READY 
            ) and self.processing_stage is not None :
            raise ValueError("Invalid processing stage status")
        
        if (self.status == ContentStatus.PROCESSING
            or self.status == ContentStatus.FAILED
            ) and not is_processing_stage_valid(self.processing_stage) :
            raise ValueError("Processing stage must have any one of the statuses")

        

        
        #error message invariant checks :
        if self.status == ContentStatus.FAILED and not is_valid_error_message(self.error_message) :
            raise ValueError("Error message cannot be empty with a failing system")
        
        if self.status != ContentStatus.FAILED and self.error_message != None :
            raise ValueError("Error message should be empty with a non-failing system")
        
        
        


    