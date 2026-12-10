import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_production_settings_reject_development_security_defaults():
    with pytest.raises(ValidationError, match="Unsafe production configuration"):
        Settings(_env_file=None, app_env="production")


def test_production_settings_accept_secure_cookie_jwt_and_origins():
    settings = Settings(
        _env_file=None,
        app_env="production",
        jwt_secret_key="a" * 32,
        auth_cookie_secure=True,
        app_cors_origins="https://terracase.example",
        voice_service_secret="secure-voice-service-secret-32chars",
    )

    assert settings.app_env == "production"
