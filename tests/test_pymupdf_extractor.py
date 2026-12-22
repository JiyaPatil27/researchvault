
from pathlib import Path

import pymupdf
import pytest

from researchvault.extraction.extractors import pymupdf_extractor
from researchvault.extraction.extractors.pymupdf_extractor import (
    PyMuPDFExtractor,
)


@pytest.fixture
def extractor() -> PyMuPDFExtractor:
    return PyMuPDFExtractor()


def create_pdf(path: Path, page_texts: list[str]) -> Path:
    document = pymupdf.open()

    for text in page_texts:
        page = document.new_page()

        if text:
            page.insert_text((72, 72), text)

    document.save(str(path))
    document.close()

    return path


class TestPyMuPDFExtractor:

    def test_extractor_has_name_and_version(self, extractor):
        assert extractor.name == "pymupdf"
        assert extractor.version.startswith("1.0.0+pymupdf-")

    def test_opens_pdf_and_returns_page_count(self, extractor, tmp_path):
        pdf_path = create_pdf(
            tmp_path / "sample.pdf",
            ["First page", "Second page", "Third page"],
        )

        with extractor.open_document(pdf_path) as document:
            assert document.page_count == 3

    def test_extracts_page_text(self, extractor, tmp_path):
        pdf_path = create_pdf(
            tmp_path / "sample.pdf",
            ["Hello from page one"],
        )

        with extractor.open_document(pdf_path) as document:
            result = document.extract_page(1)

        assert "Hello from page one" in result.text
        assert result.method == "pymupdf_text"

    def test_uses_one_based_page_numbering(self, extractor, tmp_path):
        pdf_path = create_pdf(
            tmp_path / "sample.pdf",
            ["First page marker", "Second page marker"],
        )

        with extractor.open_document(pdf_path) as document:
            first_page = document.extract_page(1)
            second_page = document.extract_page(2)

        assert "First page marker" in first_page.text
        assert "Second page marker" in second_page.text

    def test_blank_page_returns_empty_text(self, extractor, tmp_path):
        pdf_path = create_pdf(
            tmp_path / "sample.pdf",
            [""],
        )

        with extractor.open_document(pdf_path) as document:
            result = document.extract_page(1)

        assert result.text == ""
        assert result.method == "pymupdf_text"

    @pytest.mark.parametrize("page_number", [0, -1])
    def test_rejects_page_number_less_than_one(
        self,
        extractor,
        tmp_path,
        page_number,
    ):
        pdf_path = create_pdf(
            tmp_path / "sample.pdf",
            ["Page one"],
        )

        with extractor.open_document(pdf_path) as document:
            with pytest.raises(ValueError):
                document.extract_page(page_number)

    @pytest.mark.parametrize("page_number", [True, 1.5, "1"])
    def test_rejects_non_integer_page_number(
        self,
        extractor,
        tmp_path,
        page_number,
    ):
        pdf_path = create_pdf(
            tmp_path / "sample.pdf",
            ["Page one"],
        )

        with extractor.open_document(pdf_path) as document:
            with pytest.raises(TypeError):
                document.extract_page(page_number)

    def test_rejects_page_number_greater_than_page_count(
        self,
        extractor,
        tmp_path,
    ):
        pdf_path = create_pdf(
            tmp_path / "sample.pdf",
            ["Only page"],
        )

        with extractor.open_document(pdf_path) as document:
            with pytest.raises(IndexError):
                document.extract_page(2)

    def test_closes_document_when_context_exits(
        self,
        extractor,
        tmp_path,
        monkeypatch,
    ):
        pdf_path = tmp_path / "sample.pdf"
        create_pdf(pdf_path, ["Page one"])

        opened_documents = []
        original_open = pymupdf.open

        def tracking_open(*args, **kwargs):
            document = original_open(*args, **kwargs)
            opened_documents.append(document)
            return document

        monkeypatch.setattr(
            pymupdf,
            "open",
            tracking_open,
        )

        with extractor.open_document(pdf_path):
            assert opened_documents[0].is_closed is False

        assert opened_documents[0].is_closed is True

    def test_closes_document_when_extraction_raises(
        self,
        extractor,
        tmp_path,
        monkeypatch,
    ):
        pdf_path = create_pdf(tmp_path / "sample.pdf", ["Page one"])

        opened_documents = []
        original_open = pymupdf.open

        def tracking_open(*args, **kwargs):
            document = original_open(*args, **kwargs)
            opened_documents.append(document)
            return document

        monkeypatch.setattr(
            pymupdf,
            "open",
            tracking_open,
        )

        with pytest.raises(RuntimeError):
            with extractor.open_document(pdf_path) as document:
                raise RuntimeError("Simulated extraction failure")

        assert opened_documents[0].is_closed is True

    def test_invalid_pdf_error_propagates(self, extractor, tmp_path):
        invalid_pdf = tmp_path / "invalid.pdf"
        invalid_pdf.write_bytes(b"This is not a PDF")

        with pytest.raises(pymupdf.FileDataError):
            with extractor.open_document(invalid_pdf):
                pass
