"""
Document storage backends.

LocalDocumentStorage — stores files on the local filesystem (dev / single-node).
S3DocumentStorage    — stores files in any S3-compatible bucket (MinIO, AWS S3, GCS).

Both expose the same interface:
    save(complaint_id, original_name, content) -> (absolute_path_or_uri, storage_key)
    read(storage_key) -> bytes

Use get_document_storage() to get the configured backend at runtime.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import HTTPException, status
from app.core.config import get_settings

logger = logging.getLogger("terracase.storage")


# ---------------------------------------------------------------------------
# Magic-byte file signature validation
# ---------------------------------------------------------------------------

_MAGIC: dict[str, list[tuple[int, bytes]]] = {
    "application/pdf": [(0, b"%PDF")],
    "image/png": [(0, b"\x89PNG\r\n\x1a\n")],
    "image/jpeg": [(0, b"\xff\xd8\xff")],
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": [
        (0, b"PK\x03\x04")
    ],
    # text/plain: no reliable magic bytes — accept any content
    "text/plain": [],
}

_HEADER_BYTES = 16


class FileMagicError(ValueError):
    """Raised when file bytes do not match the declared MIME type."""


def validate_file_signature(content: bytes, declared_mime: str) -> None:
    """
    Raise ``FileMagicError`` when the file's magic bytes don't match
    ``declared_mime``, or when ``declared_mime`` is not in the allowed set.
    ``text/plain`` has no magic bytes and always passes.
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
    """FastAPI-friendly wrapper: raises HTTP 400 instead of FileMagicError."""
    try:
        validate_file_signature(content, declared_mime)
    except FileMagicError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


# ---------------------------------------------------------------------------
# Local filesystem backend
# ---------------------------------------------------------------------------

class LocalDocumentStorage:
    def __init__(self, root: str | None = None) -> None:
        if root is None:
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


# ---------------------------------------------------------------------------
# S3-compatible backend (MinIO / AWS S3 / GCS)
# ---------------------------------------------------------------------------

class S3StorageError(RuntimeError):
    """Raised when an S3 operation fails."""


class S3DocumentStorage:
    """
    Stores documents in an S3-compatible bucket.

    ``save`` uploads bytes with ``put_object`` and returns
    ``("s3://{bucket}/{key}", key)``.

    ``read`` fetches bytes with ``get_object`` directly (server-side read;
    no presigned URL needed for internal API use).
    """

    def __init__(
        self,
        bucket: str,
        *,
        endpoint_url: str | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        region: str = "us-east-1",
    ) -> None:
        import boto3  # type: ignore[import]
        from botocore.config import Config  # type: ignore[import]

        self.bucket = bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            region_name=region,
            config=Config(signature_version="s3v4"),
        )

    # ------------------------------------------------------------------
    # Public interface (matches LocalDocumentStorage)
    # ------------------------------------------------------------------

    def save(self, complaint_id: str, original_name: str, content: bytes) -> tuple[str, str]:
        safe_name = Path(original_name).name
        key = f"{complaint_id}/{uuid4().hex}-{safe_name}"
        try:
            self._client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=content,
            )
        except Exception as exc:
            logger.error("S3 put_object failed for key %s: %s", key, exc)
            raise S3StorageError(f"Upload failed: {exc}") from exc
        uri = f"s3://{self.bucket}/{key}"
        return uri, key

    def read(self, storage_key: str) -> bytes:
        try:
            response = self._client.get_object(Bucket=self.bucket, Key=storage_key)
            return response["Body"].read()
        except self._client.exceptions.NoSuchKey:
            raise FileNotFoundError(storage_key)
        except Exception as exc:
            logger.error("S3 get_object failed for key %s: %s", storage_key, exc)
            raise S3StorageError(f"Download failed: {exc}") from exc

    def presigned_url(self, storage_key: str, expiry_seconds: int = 3600) -> str:
        """Return a presigned GET URL for direct browser download."""
        return self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": storage_key},
            ExpiresIn=expiry_seconds,
        )


# ---------------------------------------------------------------------------
# Factory — returns the configured backend
# ---------------------------------------------------------------------------

_storage_instance: LocalDocumentStorage | S3DocumentStorage | None = None


def get_document_storage() -> LocalDocumentStorage | S3DocumentStorage:
    """
    Return the document storage backend specified by STORAGE_PROVIDER.

    Instances are cached for the lifetime of the process (settings are
    immutable after startup).  Call reset_document_storage() in tests
    to clear the cache between fixture setups.
    """
    global _storage_instance
    if _storage_instance is not None:
        return _storage_instance

    settings = get_settings()
    provider = settings.storage_provider.strip().lower()

    if provider == "s3":
        if not settings.s3_bucket:
            raise S3StorageError(
                "S3_BUCKET must be set when STORAGE_PROVIDER=s3"
            )
        _storage_instance = S3DocumentStorage(
            bucket=settings.s3_bucket,
            endpoint_url=settings.s3_endpoint_url,
            access_key_id=settings.s3_access_key_id,
            secret_access_key=settings.s3_secret_access_key,
            region=settings.s3_region,
        )
        logger.info("Document storage: S3 bucket=%s endpoint=%s", settings.s3_bucket, settings.s3_endpoint_url)
    else:
        _storage_instance = LocalDocumentStorage(root=settings.document_storage_root)
        logger.info("Document storage: local root=%s", settings.document_storage_root)

    return _storage_instance


def reset_document_storage() -> None:
    """Clear the cached storage instance. Use in tests only."""
    global _storage_instance
    _storage_instance = None
