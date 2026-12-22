from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

#represents the immediate result of extracting one page, a temporary result returned by the extractor.
@dataclass(frozen= True)
class ExtractedPageContent :
    text : str
    method : str

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TypeError("text must be a string")

        if not isinstance(self.method, str) or not self.method.strip():
            raise ValueError("method must be a non-empty string")
        

#An abstract base class requires implementations to inherit from it. A protocol only requires them to satisfy its structure.        
class OpenedDocument(Protocol) :
    """
    Represents an opened document that supports page-level extraction.

    """

    @property
    def page_count(self) -> int :
        ...
    
    def extract_page(self, page_number : int) -> ExtractedPageContent :
        """
        Extract a single page.

        Page numbering is 1-based.
        """
        ...
    
#This is the actual extractor interface.    
class DocumentExtractor(Protocol) :
    """
    Contract that all document extractors must satisfy.
    """

    name : str
    version : str

    def open_document(self, path : Path) :
        """
        Open a document and return a context manager.

        The document must be closed when the context manager exits.
        """
        ...

    
    


