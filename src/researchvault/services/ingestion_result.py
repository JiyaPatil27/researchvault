from dataclasses import dataclass

from researchvault.models.document import Document
from researchvault.models.document_contents import DocumentContent
from researchvault.models.document_version import DocumentVersion


@dataclass(frozen=True)
class IngestionResult:
    document: Document
    content: DocumentContent
    version: DocumentVersion
    content_reused: bool