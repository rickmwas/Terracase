"""
Tests for the S3 document storage adapter and get_document_storage() factory (T1-4).
"""
from __future__ import annotations

import io
import pytest
from unittest.mock import MagicMock, patch, PropertyMock

from app.services.storage import (
    LocalDocumentStorage,
    S3DocumentStorage,
    S3StorageError,
    get_document_storage,
    reset_document_storage,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_s3_client(put_ok=True, get_body=b"file content"):
    """Return a mocked boto3 S3 client."""
    client = MagicMock()
    if put_ok:
        client.put_object.return_value = {"ResponseMetadata": {"HTTPStatusCode": 200}}
    else:
        client.put_object.side_effect = Exception("S3 unavailable")

    response_body = MagicMock()
    response_body.read.return_value = get_body
    client.get_object.return_value = {"Body": response_body}

    # make NoSuchKey a real exception type for isinstance checks
    client.exceptions = MagicMock()
    client.exceptions.NoSuchKey = KeyError
    return client


# ---------------------------------------------------------------------------
# S3DocumentStorage — save
# ---------------------------------------------------------------------------

def test_s3_save_returns_s3_uri_and_key():
    s3_client = _make_s3_client()
    storage = S3DocumentStorage.__new__(S3DocumentStorage)
    storage.bucket = "tc-docs"
    storage._client = s3_client

    uri, key = storage.save("complaint-123", "brief.pdf", b"%PDF content")

    assert uri.startswith("s3://tc-docs/")
    assert "complaint-123/" in key
    assert key.endswith("brief.pdf")
    s3_client.put_object.assert_called_once()
    call_kwargs = s3_client.put_object.call_args.kwargs
    assert call_kwargs["Bucket"] == "tc-docs"
    assert call_kwargs["Body"] == b"%PDF content"


def test_s3_save_raises_on_put_failure():
    s3_client = _make_s3_client(put_ok=False)
    storage = S3DocumentStorage.__new__(S3DocumentStorage)
    storage.bucket = "tc-docs"
    storage._client = s3_client

    with pytest.raises(S3StorageError, match="Upload failed"):
        storage.save("complaint-abc", "doc.txt", b"hello")


def test_s3_save_key_contains_complaint_id_prefix():
    s3_client = _make_s3_client()
    storage = S3DocumentStorage.__new__(S3DocumentStorage)
    storage.bucket = "tc-docs"
    storage._client = s3_client

    _, key = storage.save("complaint-xyz", "evidence.png", b"\x89PNG\r\n\x1a\n")
    assert key.startswith("complaint-xyz/")


# ---------------------------------------------------------------------------
# S3DocumentStorage — read
# ---------------------------------------------------------------------------

def test_s3_read_returns_body():
    expected = b"retrieved file bytes"
    s3_client = _make_s3_client(get_body=expected)
    storage = S3DocumentStorage.__new__(S3DocumentStorage)
    storage.bucket = "tc-docs"
    storage._client = s3_client

    result = storage.read("complaint-123/abc-brief.pdf")

    assert result == expected
    s3_client.get_object.assert_called_once_with(
        Bucket="tc-docs", Key="complaint-123/abc-brief.pdf"
    )


def test_s3_read_raises_file_not_found_on_no_such_key():
    s3_client = _make_s3_client()
    # make get_object raise NoSuchKey (simulated as the client's exception type)
    s3_client.get_object.side_effect = s3_client.exceptions.NoSuchKey("missing")
    storage = S3DocumentStorage.__new__(S3DocumentStorage)
    storage.bucket = "tc-docs"
    storage._client = s3_client

    with pytest.raises(FileNotFoundError):
        storage.read("complaint-123/missing.pdf")


# ---------------------------------------------------------------------------
# get_document_storage() factory
# ---------------------------------------------------------------------------

def test_factory_returns_local_when_provider_is_local(tmp_path):
    reset_document_storage()
    with patch("app.core.config.get_settings") as mock_get:
        settings = MagicMock()
        settings.storage_provider = "local"
        settings.document_storage_root = str(tmp_path)
        mock_get.return_value = settings
        with patch("app.services.storage.get_settings", mock_get):
            storage = get_document_storage()
    assert isinstance(storage, LocalDocumentStorage)
    reset_document_storage()


def test_factory_returns_s3_when_provider_is_s3(tmp_path):
    reset_document_storage()
    with patch("app.core.config.get_settings") as mock_get, \
         patch("boto3.client") as mock_boto:
        mock_boto.return_value = MagicMock()
        settings = MagicMock()
        settings.storage_provider = "s3"
        settings.s3_bucket = "my-bucket"
        settings.s3_endpoint_url = "http://minio:9000"
        settings.s3_access_key_id = "minioadmin"
        settings.s3_secret_access_key = "minioadmin"
        settings.s3_region = "us-east-1"
        mock_get.return_value = settings
        with patch("app.services.storage.get_settings", mock_get):
            storage = get_document_storage()
    assert isinstance(storage, S3DocumentStorage)
    reset_document_storage()


def test_factory_raises_when_s3_bucket_missing():
    reset_document_storage()
    with patch("app.services.storage.get_settings") as mock_get:
        settings = MagicMock()
        settings.storage_provider = "s3"
        settings.s3_bucket = None
        mock_get.return_value = settings
        with pytest.raises(S3StorageError, match="S3_BUCKET"):
            get_document_storage()
    reset_document_storage()


def test_factory_is_cached(tmp_path):
    reset_document_storage()
    with patch("app.services.storage.get_settings") as mock_get:
        settings = MagicMock()
        settings.storage_provider = "local"
        settings.document_storage_root = str(tmp_path)
        mock_get.return_value = settings
        s1 = get_document_storage()
        s2 = get_document_storage()
    assert s1 is s2  # same instance returned both times
    reset_document_storage()


# ---------------------------------------------------------------------------
# Production validator: S3 without bucket raises
# ---------------------------------------------------------------------------

def test_production_config_rejects_s3_without_bucket():
    from pydantic import ValidationError
    from app.core.config import Settings

    with pytest.raises(ValidationError, match="S3_BUCKET"):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key="a" * 32,
            auth_cookie_secure=True,
            app_cors_origins="https://terracase.example.com",
            storage_provider="s3",
            s3_bucket=None,
            s3_access_key_id=None,
        )


def test_production_config_accepts_s3_with_bucket():
    from app.core.config import Settings

    s = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret_key="a" * 32,
        auth_cookie_secure=True,
        app_cors_origins="https://terracase.example.com",
        storage_provider="s3",
        s3_bucket="tc-prod",
        s3_access_key_id="AKIAIOSFODNN7EXAMPLE",
        s3_secret_access_key="secret",
        voice_service_secret="secure-voice-service-secret-32chars",
    )
    assert s.storage_provider == "s3"
