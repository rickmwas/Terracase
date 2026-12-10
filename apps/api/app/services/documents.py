from __future__ import annotations

from dataclasses import dataclass
import hashlib
from io import BytesIO
import logging
import os
import re
from enum import Enum

import pymupdf
import pytesseract
from docx import Document as WordDocument
from PIL import Image

from app.core.config import get_settings
from app.services.storage import LocalDocumentStorage

logger = logging.getLogger("terracase.documents")

MAX_EXTRACTED_CHARACTERS = 2_000_000
MAX_IMAGE_PIXELS = 20_000_000
MAX_PDF_PAGES = 50


# ---------------------------------------------------------------------------
# Malware scanning
# ---------------------------------------------------------------------------

class MalwareScanResult(str, Enum):
    CLEAN    = "clean"
    INFECTED = "infected"
    ERROR    = "error"       # scanner unavailable — treat as blocked in production


def scan_document(content: bytes) -> MalwareScanResult:
    """
    Scan file bytes for malware.

    MALWARE_SCANNER=none  → always returns CLEAN (dev/test only).
    MALWARE_SCANNER=clamav → connects to ClamAV via socket or TCP.
        Returns INFECTED if a threat is found, ERROR if ClamAV is unreachable.
    """
    settings = get_settings()
    scanner = settings.malware_scanner.strip().lower()

    if scanner == "none":
        return MalwareScanResult.CLEAN

    if scanner == "clamav":
        try:
            import pyclamd  # type: ignore[import]
            cd: pyclamd.ClamdNetworkSocket | pyclamd.ClamdUnixSocket
            if settings.clamav_socket:
                cd = pyclamd.ClamdUnixSocket(filename=settings.clamav_socket)
            else:
                cd = pyclamd.ClamdNetworkSocket(
                    host=settings.clamav_host,
                    port=settings.clamav_port,
                )
            # ping to check connectivity before scanning
            if not cd.ping():
                logger.error("ClamAV ping failed — scanner may be starting up")
                return MalwareScanResult.ERROR
            result = cd.scan_stream(content)
            if result is None:
                return MalwareScanResult.CLEAN
            # result is a dict: {'stream': ('FOUND', 'Virus.Name')}
            status = result.get("stream", ("OK",))[0]
            return MalwareScanResult.INFECTED if status == "FOUND" else MalwareScanResult.CLEAN
        except Exception as exc:
            logger.error("Malware scan failed: %s", exc)
            return MalwareScanResult.ERROR

    logger.warning("Unknown MALWARE_SCANNER value '%s'; treating as clean", scanner)
    return MalwareScanResult.CLEAN


@dataclass(frozen=True)
class ExtractedParagraph:
    paragraph_index: int
    text: str
    char_start: int
    char_end: int


@dataclass(frozen=True)
class ExtractedPage:
    page_number: int
    text: str
    char_start: int
    char_end: int
    extraction_method: str
    confidence: float
    paragraphs: list[ExtractedParagraph]


@dataclass(frozen=True)
class ExtractedDocument:
    full_text: str
    sha256: str
    page_count: int
    extraction_method: str
    extraction_confidence: float
    pages: list[ExtractedPage]


@dataclass(frozen=True)
class DocumentChunkPayload:
    chunk_index: int
    page_number: int | None
    paragraph_index: int | None
    char_start: int
    char_end: int
    content: str


class DocumentExtractionError(Exception):
    pass


def extract_document_text(storage: LocalDocumentStorage, storage_key: str, content_type: str) -> str:
    content = storage.read(storage_key)
    if content_type == "text/plain":
        try:
            return _limit_text(content.decode("utf-8-sig"))
        except UnicodeDecodeError as exc:
            raise DocumentExtractionError("Text document is not valid UTF-8.") from exc

    if content_type == "application/pdf":
        return _extract_pdf(content)
    if content_type in {"image/jpeg", "image/png"}:
        return _extract_image(content)
    if content_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        return _extract_word_document(content)
    raise DocumentExtractionError("Text extraction is not supported for this file type.")


def _extract_pdf(content: bytes) -> str:
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise DocumentExtractionError("The PDF could not be opened.") from exc

    with document:
        if document.page_count > MAX_PDF_PAGES:
            raise DocumentExtractionError(f"PDFs are limited to {MAX_PDF_PAGES} pages for extraction.")
        pages = [page.get_text("text").strip() for page in document]
        text = "\n\n".join(page for page in pages if page)
        if text.strip():
            return _limit_text(text)
        if get_settings().ocr_provider.lower() != "tesseract":
            raise DocumentExtractionError("This scanned PDF requires the local Tesseract OCR provider.")
        if document.page_count == 0:
            raise DocumentExtractionError("The PDF contains no pages.")
        try:
            return _limit_text("\n\n".join(_ocr_pdf_page(page) for page in document))
        except pytesseract.TesseractNotFoundError as exc:
            raise DocumentExtractionError("Tesseract OCR is not installed or is not on PATH.") from exc
        except pytesseract.TesseractError as exc:
            raise DocumentExtractionError(f"Tesseract OCR failed: {exc}") from exc


def _ocr_pdf_page(page: pymupdf.Page) -> str:
    pixmap = page.get_pixmap(matrix=pymupdf.Matrix(2, 2))
    if pixmap.width * pixmap.height > MAX_IMAGE_PIXELS:
        raise DocumentExtractionError("PDF pages are limited to 20 megapixels for OCR.")
    try:
        _configure_tesseract()
        return pytesseract.image_to_string(pixmap.pil_image(), timeout=60)
    except RuntimeError as exc:
        raise DocumentExtractionError(f"Tesseract OCR failed or timed out: {exc}") from exc


def _extract_image(content: bytes) -> str:
    try:
        image = Image.open(BytesIO(content))
        if image.width * image.height > MAX_IMAGE_PIXELS:
            raise DocumentExtractionError("Images are limited to 20 megapixels for OCR.")
        image.load()
        _configure_tesseract()
        return _limit_text(pytesseract.image_to_string(image, timeout=60))
    except DocumentExtractionError:
        raise
    except (OSError, Image.DecompressionBombError) as exc:
        raise DocumentExtractionError("The image could not be opened safely for OCR.") from exc
    except pytesseract.TesseractNotFoundError as exc:
        raise DocumentExtractionError("Tesseract OCR is not installed or is not on PATH.") from exc
    except pytesseract.TesseractError as exc:
        raise DocumentExtractionError(f"Tesseract OCR failed: {exc}") from exc


def _configure_tesseract() -> None:
    settings = get_settings()
    command = getattr(settings, "tesseract_cmd", None)
    data_directory = getattr(settings, "tesseract_data_dir", None)
    if command:
        pytesseract.pytesseract.tesseract_cmd = command
    if data_directory:
        os.environ["TESSDATA_PREFIX"] = data_directory


def _extract_word_document(content: bytes) -> str:
    try:
        document = WordDocument(BytesIO(content))
    except Exception as exc:
        raise DocumentExtractionError("The Word document could not be opened.") from exc
    paragraphs = [paragraph.text.strip() for paragraph in document.paragraphs if paragraph.text.strip()]
    tables = [
        " | ".join(cell.text.strip() for cell in row.cells)
        for table in document.tables
        for row in table.rows
    ]
    return _limit_text("\n".join([*paragraphs, *tables]))


def _limit_text(text: str) -> str:
    if len(text) > MAX_EXTRACTED_CHARACTERS:
        raise DocumentExtractionError(
            f"Extracted text exceeds the {MAX_EXTRACTED_CHARACTERS:,}-character limit."
        )
    return text


def _split_paragraphs(text: str, page_offset: int) -> list[ExtractedParagraph]:
    paragraphs: list[ExtractedParagraph] = []
    cursor = 0
    for idx, block in enumerate(re.split(r"\n\s*\n+", text)):
        cleaned = block.strip()
        if not cleaned:
            continue
        pos = text.find(cleaned, cursor)
        if pos == -1:
            pos = cursor
        paragraphs.append(
            ExtractedParagraph(
                paragraph_index=idx + 1,
                text=cleaned,
                char_start=page_offset + pos,
                char_end=page_offset + pos + len(cleaned),
            )
        )
        cursor = pos + len(cleaned)
    return paragraphs


def extract_document_with_provenance(
    storage: LocalDocumentStorage, storage_key: str, content_type: str
) -> ExtractedDocument:
    content = storage.read(storage_key)
    return extract_bytes_with_provenance(content, content_type)


def extract_bytes_with_provenance(content: bytes, content_type: str) -> ExtractedDocument:
    sha256 = hashlib.sha256(content).hexdigest()
    if content_type == "text/plain":
        try:
            text = _limit_text(content.decode("utf-8-sig"))
        except UnicodeDecodeError as exc:
            raise DocumentExtractionError("Text document is not valid UTF-8.") from exc
        page = ExtractedPage(
            page_number=1,
            text=text,
            char_start=0,
            char_end=len(text),
            extraction_method="utf8_text",
            confidence=1.0,
            paragraphs=_split_paragraphs(text, 0),
        )
        return ExtractedDocument(
            full_text=text,
            sha256=sha256,
            page_count=1,
            extraction_method="utf8_text",
            extraction_confidence=1.0,
            pages=[page],
        )

    if content_type == "application/pdf":
        return _extract_pdf_with_provenance(content, sha256)

    if content_type in {"image/jpeg", "image/png"}:
        text = _extract_image(content)
        page = ExtractedPage(
            page_number=1,
            text=text,
            char_start=0,
            char_end=len(text),
            extraction_method="pytesseract_ocr",
            confidence=0.75,
            paragraphs=_split_paragraphs(text, 0),
        )
        return ExtractedDocument(
            full_text=text,
            sha256=sha256,
            page_count=1,
            extraction_method="pytesseract_ocr",
            extraction_confidence=0.75,
            pages=[page],
        )

    if content_type == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
        text = _extract_word_document(content)
        page = ExtractedPage(
            page_number=1,
            text=text,
            char_start=0,
            char_end=len(text),
            extraction_method="python_docx",
            confidence=0.98,
            paragraphs=_split_paragraphs(text, 0),
        )
        return ExtractedDocument(
            full_text=text,
            sha256=sha256,
            page_count=1,
            extraction_method="python_docx",
            extraction_confidence=0.98,
            pages=[page],
        )

    raise DocumentExtractionError("Text extraction is not supported for this file type.")


def _extract_pdf_with_provenance(content: bytes, sha256: str) -> ExtractedDocument:
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except Exception as exc:
        raise DocumentExtractionError("The PDF could not be opened.") from exc

    with document:
        if document.page_count > MAX_PDF_PAGES:
            raise DocumentExtractionError(f"PDFs are limited to {MAX_PDF_PAGES} pages for extraction.")
        if document.page_count == 0:
            raise DocumentExtractionError("The PDF contains no pages.")

        raw_pages = [page.get_text("text").strip() for page in document]
        uses_ocr = not any(raw_pages)
        if uses_ocr:
            if get_settings().ocr_provider.lower() != "tesseract":
                raise DocumentExtractionError("This scanned PDF requires the local Tesseract OCR provider.")
            try:
                raw_pages = [_ocr_pdf_page(page).strip() for page in document]
            except pytesseract.TesseractNotFoundError as exc:
                raise DocumentExtractionError("Tesseract OCR is not installed or is not on PATH.") from exc
            except pytesseract.TesseractError as exc:
                raise DocumentExtractionError(f"Tesseract OCR failed: {exc}") from exc

        method = "pytesseract_ocr" if uses_ocr else "pymupdf_text"
        confidence = 0.75 if uses_ocr else 0.99
        pages: list[ExtractedPage] = []
        offset = 0
        non_empty_texts: list[str] = []
        for idx, page_text in enumerate(raw_pages, start=1):
            if page_text:
                non_empty_texts.append(page_text)
            char_start = offset
            char_end = offset + len(page_text)
            pages.append(
                ExtractedPage(
                    page_number=idx,
                    text=page_text,
                    char_start=char_start,
                    char_end=char_end,
                    extraction_method=method,
                    confidence=confidence,
                    paragraphs=_split_paragraphs(page_text, char_start),
                )
            )
            offset = char_end + (2 if page_text else 0)

        full_text = _limit_text("\n\n".join(non_empty_texts))
        return ExtractedDocument(
            full_text=full_text,
            sha256=sha256,
            page_count=len(raw_pages),
            extraction_method=method,
            extraction_confidence=confidence,
            pages=pages,
        )


def chunk_extracted_document(
    extracted: ExtractedDocument,
    *,
    max_chars: int = 900,
    overlap_chars: int = 150,
) -> list[DocumentChunkPayload]:
    chunks: list[DocumentChunkPayload] = []
    chunk_idx = 0
    for page in extracted.pages:
        if not page.text.strip():
            continue
        paragraphs = page.paragraphs or [
            ExtractedParagraph(
                paragraph_index=1,
                text=page.text.strip(),
                char_start=page.char_start,
                char_end=page.char_end,
            )
        ]
        buffer = ""
        buf_start = paragraphs[0].char_start
        buf_para = paragraphs[0].paragraph_index
        buf_end = paragraphs[0].char_end

        for para in paragraphs:
            if len(para.text) > max_chars:
                if buffer:
                    chunks.append(
                        DocumentChunkPayload(
                            chunk_index=chunk_idx,
                            page_number=page.page_number,
                            paragraph_index=buf_para,
                            char_start=buf_start,
                            char_end=buf_end,
                            content=buffer,
                        )
                    )
                    chunk_idx += 1
                    buffer = ""
                step = max(max_chars - overlap_chars, 1)
                for pos in range(0, len(para.text), step):
                    piece = para.text[pos : pos + max_chars].strip()
                    if not piece:
                        continue
                    chunks.append(
                        DocumentChunkPayload(
                            chunk_index=chunk_idx,
                            page_number=page.page_number,
                            paragraph_index=para.paragraph_index,
                            char_start=para.char_start + pos,
                            char_end=para.char_start + pos + len(piece),
                            content=piece,
                        )
                    )
                    chunk_idx += 1
                buf_start = para.char_end
                buf_para = para.paragraph_index
                buf_end = para.char_end
                continue

            candidate = f"{buffer}\n\n{para.text}" if buffer else para.text
            if len(candidate) <= max_chars:
                if not buffer:
                    buf_start = para.char_start
                    buf_para = para.paragraph_index
                buffer = candidate
                buf_end = para.char_end
            else:
                chunks.append(
                    DocumentChunkPayload(
                        chunk_index=chunk_idx,
                        page_number=page.page_number,
                        paragraph_index=buf_para,
                        char_start=buf_start,
                        char_end=buf_end,
                        content=buffer,
                    )
                )
                chunk_idx += 1
                buffer = para.text
                buf_start = para.char_start
                buf_para = para.paragraph_index
                buf_end = para.char_end

        if buffer:
            chunks.append(
                DocumentChunkPayload(
                    chunk_index=chunk_idx,
                    page_number=page.page_number,
                    paragraph_index=buf_para,
                    char_start=buf_start,
                    char_end=buf_end,
                    content=buffer,
                )
            )
            chunk_idx += 1

    return chunks
