from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, status


# ---------------------------------------------------------------------------
# Magic-byte signatures for every MIME type we accept
# Each entry is a list of (offset, bytes) tuples — all must match.
# ---------------------------------------------------------------------------
_MAGIC: dict[str, list[tuple[int, bytes]]] = {
    "application/pdf": [(0, b"%PDF")],
    "image/png": [(0, b"\x89PNG\r\n\x1a\n")],
    "image/jpeg": [(0, b"\xff\xd8\xff")],
    # DOCX is a ZIP archive: PK header
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": [
        (0, b"PK\x03\x04")
    ],
    # text/plain: no reliable magic bytes — accept any content
    "text/plain": [],
}

# How many bytes to read for the header check (longest signature + max offset)
_HEADER_BYTES = 16


class FileMagicError(ValueError):
    """Raised when file bytes do not match the declared MIME type."""


def validate_file_signature(content: bytes, declared_mime: str) -> None:
    """
    Raise ``FileMagicError`` when the file's magic bytes do not match
    ``declared_mime``.

    Rules:
    - ``declared_mime`` must be in the allowed set, otherwise raises too.
    - ``text/plain`` has no magic bytes and always passes.
    - Comparison is against the leading ``_HEADER_BYTES`` bytes only.
    """
    signatures = _MAGIC.get(declared_mime)
    if signatures is None:
        raise FileMagicError(
            f"MIME type '{declared_mime}' is not in the allowed set: "
            f"{sorted(_MAGIC)}"
        )
    header = content[:_HEADER_BYTES]
    for offset, expected in signatures:
        actual = header[offset : offset + len(expected)]
        if actual != expected:
            raise FileMagicError(
                f"File content does not match declared MIME type '{declared_mime}'. "
                "Upload the correct file or select the right document type."
            )


def reject_mismatched_upload(content: bytes, declared_mime: str) -> None:
    """
    FastAPI-friendly wrapper: raises HTTP 400 instead of ``FileMagicError``.
    Call this from every upload endpoint before persisting the file.
    """
    try:
        validate_file_signature(content, declared_mime)
    except FileMagicError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


# ---------------------------------------------------------------------------
# Storage backends
# ---------------------------------------------------------------------------

class LocalDocumentStorage:
    def __init__(self, root: str | None = None) -> None:
        if root is None:
            from app.core.config import get_settings
            root = get_settings().document_storage_root
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, complaint_id: str, original_name: str, content: bytes) -> tuple[str, str]:
        safe_name = Path(original_name).name
        directory = self.root / complaint_id
        directory.mkdir(parents=True, exist_ok=True)
        key = f"{uuid4().hex}-{safe_name}"
        path = directory / key
        path.write_bytes(content)
        relative_key = f"{complaint_id}/{key}"
        return str(path), relative_key

    def read(self, storage_key: str) -> bytes:
        path = (self.root / storage_key).resolve()
        if self.root.resolve() not in path.parents:
            raise FileNotFoundError(storage_key)
        if not path.exists():
            raise FileNotFoundError(storage_key)
        return path.read_bytes()
