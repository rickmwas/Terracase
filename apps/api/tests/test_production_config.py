"""
Tests for production startup configuration hardening (T1-2).

Verifies that all known placeholder JWT secrets are rejected in production,
and that the validator passes with a properly configured secret.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


_SECURE = dict(
    app_env="production",
    jwt_secret_key="a" * 32,
    auth_cookie_secure=True,
    app_cors_origins="https://terracase.example.com",
    voice_service_secret="secure-voice-svc-secret-32-chars-xx",
)


# ---------------------------------------------------------------------------
# Original placeholder (default in config.py)
# ---------------------------------------------------------------------------

def test_rejects_original_placeholder():
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key="change-me-before-production",
            auth_cookie_secure=True,
            app_cors_origins="https://terracase.example.com",
        )


# ---------------------------------------------------------------------------
# Docker-compose placeholder
# ---------------------------------------------------------------------------

def test_rejects_docker_compose_placeholder():
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key="change-this-in-production",
            auth_cookie_secure=True,
            app_cors_origins="https://terracase.example.com",
        )


# ---------------------------------------------------------------------------
# Interpolation failure leaves literal template string
# ---------------------------------------------------------------------------

def test_rejects_unresolved_env_interpolation():
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key="${JWT_SECRET_KEY}",
            auth_cookie_secure=True,
            app_cors_origins="https://terracase.example.com",
        )


# ---------------------------------------------------------------------------
# Too short (< 32 chars) but not a known placeholder
# ---------------------------------------------------------------------------

def test_rejects_short_secret():
    with pytest.raises(ValidationError, match="JWT_SECRET_KEY"):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key="tooshort",
            auth_cookie_secure=True,
            app_cors_origins="https://terracase.example.com",
        )


# ---------------------------------------------------------------------------
# Valid production configuration
# ---------------------------------------------------------------------------

def test_accepts_secure_production_config():
    s = Settings(_env_file=None, **_SECURE)
    assert s.app_env == "production"
    assert s.auth_cookie_secure is True


# ---------------------------------------------------------------------------
# Development mode — placeholders are allowed
# ---------------------------------------------------------------------------

def test_allows_placeholder_in_development():
    s = Settings(
        _env_file=None,
        app_env="development",
        jwt_secret_key="change-me-before-production",
        auth_cookie_secure=False,
        app_cors_origins="http://localhost:3000",
    )
    assert s.app_env == "development"


def test_allows_docker_compose_placeholder_in_development():
    s = Settings(
        _env_file=None,
        app_env="development",
        jwt_secret_key="change-this-in-production",
        auth_cookie_secure=False,
        app_cors_origins="http://localhost:3000",
    )
    assert s.jwt_secret_key == "change-this-in-production"


# ---------------------------------------------------------------------------
# Insecure cookie rejected in production
# ---------------------------------------------------------------------------

def test_rejects_insecure_cookie_in_production():
    with pytest.raises(ValidationError, match="AUTH_COOKIE_SECURE"):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key="a" * 32,
            auth_cookie_secure=False,
            app_cors_origins="https://terracase.example.com",
        )


# ---------------------------------------------------------------------------
# HTTP origin rejected in production
# ---------------------------------------------------------------------------

def test_rejects_http_cors_origin_in_production():
    with pytest.raises(ValidationError, match="APP_CORS_ORIGINS"):
        Settings(
            _env_file=None,
            app_env="production",
            jwt_secret_key="a" * 32,
            auth_cookie_secure=True,
            app_cors_origins="http://terracase.example.com",
        )
