"""
Tests for magic-byte file signature validation (T1-3).
"""
from __future__ import annotations

import io
import pytest
from fastapi import HTTPException

from app.services.storage import FileMagicError, validate_file_signature, reject_mismatched_upload


# ---------------------------------------------------------------------------
# Real magic bytes for each supported type
# ---------------------------------------------------------------------------

PDF_HEADER = b"%PDF-1.4 some content here"
PNG_HEADER = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20
JPEG_HEADER = b"\xff\xd8\xff\xe0" + b"\x00" * 20
DOCX_HEADER = b"PK\x03\x04" + b"\x00" * 20  # ZIP / OOXML
TEXT_CONTENT = b"This is a plain text file with no magic bytes."


# ---------------------------------------------------------------------------
# validate_file_signature — happy paths
# ---------------------------------------------------------------------------

def test_pdf_valid():
    validate_file_signature(PDF_HEADER, "application/pdf")


def test_png_valid():
    validate_file_signature(PNG_HEADER, "image/png")


def test_jpeg_valid():
    validate_file_signature(JPEG_HEADER, "image/jpeg")


def test_docx_valid():
    validate_file_signature(DOCX_HEADER, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")


def test_text_plain_always_valid():
    # text/plain has no magic bytes — anything passes
    validate_file_signature(TEXT_CONTENT, "text/plain")
    validate_file_signature(b"", "text/plain")
    validate_file_signature(PDF_HEADER, "text/plain")  # even a PDF header is fine as text/plain


# ---------------------------------------------------------------------------
# validate_file_signature — mismatch cases
# ---------------------------------------------------------------------------

def test_png_disguised_as_pdf():
    with pytest.raises(FileMagicError, match="application/pdf"):
        validate_file_signature(PNG_HEADER, "application/pdf")


def test_pdf_disguised_as_png():
    with pytest.raises(FileMagicError, match="image/png"):
        validate_file_signature(PDF_HEADER, "image/png")


def test_jpeg_disguised_as_png():
    with pytest.raises(FileMagicError, match="image/png"):
        validate_file_signature(JPEG_HEADER, "image/png")


def test_text_disguised_as_pdf():
    with pytest.raises(FileMagicError, match="application/pdf"):
        validate_file_signature(TEXT_CONTENT, "application/pdf")


def test_empty_bytes_rejected_for_pdf():
    with pytest.raises(FileMagicError):
        validate_file_signature(b"", "application/pdf")


def test_unknown_mime_raises():
    with pytest.raises(FileMagicError, match="not in the allowed set"):
        validate_file_signature(b"whatever", "application/octet-stream")


# ---------------------------------------------------------------------------
# reject_mismatched_upload — HTTP 400 wrapper
# ---------------------------------------------------------------------------

def test_reject_raises_http_400_on_mismatch():
    with pytest.raises(HTTPException) as exc_info:
        reject_mismatched_upload(TEXT_CONTENT, "application/pdf")
    assert exc_info.value.status_code == 400


def test_reject_does_not_raise_on_valid_pdf():
    reject_mismatched_upload(PDF_HEADER, "application/pdf")  # must not raise


def test_reject_does_not_raise_on_text_plain():
    reject_mismatched_upload(b"hello world", "text/plain")


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------

def test_very_short_content_rejected_for_png():
    # Only 4 bytes — not enough for the 8-byte PNG signature
    with pytest.raises(FileMagicError):
        validate_file_signature(b"\x89PNG", "image/png")


def test_pdf_with_bom_prefix_rejected():
    # UTF-8 BOM before %PDF — not a valid PDF magic
    with pytest.raises(FileMagicError):
        validate_file_signature(b"\xef\xbb\xbf%PDF-1.4", "application/pdf")
