
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import pymupdf

from researchvault.extraction.extractors.base import ExtractedPageContent, OpenedDocument


class _PyMuPDFOpenedDocument :
    """
    Adapter around a PyMuPDF document.

    Exposes the one-based page numbering expected by ResearchVault.
    """

    def __init__(self, document : pymupdf.Document) -> None :
        self._document = document
    
    @property
    def page_count(self) -> int :
        return self._document.page_count

    def extract_page(self, page_number : int) -> ExtractedPageContent :
        if isinstance(page_number, bool) or not isinstance(page_number, int):
            raise TypeError("page_number must be an integer")

        if page_number < 1:
            raise ValueError("page_number must be greater than or equal to 1")

        if page_number > self.page_count:
            raise IndexError(
                f"Page number {page_number} is out of range. "
                f"Document contains {self.page_count} pages."
            )
        
        # ResearchVault uses 1-based numbering.
        # PyMuPDF uses 0-based indexing.
        page_index = page_number - 1

        page = self._document.load_page(page_index)
        text = page.get_text("text", sort=True)

        return ExtractedPageContent(
            text=text,
            method="pymupdf_text",
        )
    
class PyMuPDFExtractor :
    """
    Extracts text from PDF documents using PyMuPDF.
    """

    name = "pymupdf"

    version = f"1.0.0+pymupdf-{pymupdf.VersionBind}"

    @contextmanager
    def open_document(self, path: Path,) -> Iterator[OpenedDocument]:
        document = pymupdf.open(str(path))

        try:
            yield _PyMuPDFOpenedDocument(document)
        finally:
            document.close()