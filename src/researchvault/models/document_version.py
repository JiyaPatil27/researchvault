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


def is_valid_datetime(dt : datetime) -> bool : 
    if not isinstance(dt, datetime):
        return False
    if dt.tzinfo is None or dt.utcoffset() is None : 
        return False
    return True


@dataclass
class DocumentVersion :
    document_id : uuid.UUID
    content_id : uuid.UUID
    id : uuid.UUID = field(default_factory= uuid.uuid4)
    created_at : datetime = field(default_factory= utc_now)
    superseded_at : datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.document_id, uuid.UUID):
            raise ValueError("document id must be a valid UUID")
        
        if not isinstance(self.id, uuid.UUID):
            raise ValueError("Invalid document version id")
        
        if not isinstance(self.content_id, uuid.UUID):
            raise ValueError("content id must be a valid UUID")
        
        #time-zone aware times
        if not is_valid_datetime(self.created_at) :
            raise ValueError("Naive created_at datetime is not allowed; must be timezone-aware.")
        if self.superseded_at is not None:
            if not is_valid_datetime(self.superseded_at) :
                raise ValueError("Naive superseded_at datetime is not allowed; must be timezone-aware.")
            self.superseded_at = self.superseded_at.astimezone(timezone.utc)
        
        #normalize received time to utc : user may send local timezone
        self.created_at = self.created_at.astimezone(timezone.utc)
        
        
        
       
        
        
        



    