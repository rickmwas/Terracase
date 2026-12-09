from functools import lru_cache
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "TerraCase"
    app_env: str = "development"
    api_v1_prefix: str = "/api/v1"
    database_url: str = "postgresql+asyncpg://terracase:terracase@localhost:5432/terracase"
    test_database_url: str = "sqlite+aiosqlite:///./terracase-test.db"
    redis_url: str = "redis://localhost:6379/0"
    jwt_secret_key: str = "change-me-before-production"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60
    refresh_token_expire_days: int = 14
    password_reset_expire_minutes: int = 30
    auth_cookie_name: str = "terracase_refresh"
    auth_cookie_secure: bool = False
    app_cors_origins: str = "http://localhost:3000"
    ai_provider: str = "none"
    ai_api_key: str | None = None
    ai_model: str | None = None
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.0-flash"
    ollama_base_url: str = "http://localhost:11434"
    ollama_chat_model: str = "llama3.1"
    ollama_embed_model: str = "nomic-embed-text"
    fastembed_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    ai_embedding_provider: str = "fastembed"
    ai_embedding_dimensions: int = Field(default=384, ge=32, le=4096)
    ai_embedding_version: str = "v1"
    ai_rerank_provider: str = "none"
    require_malware_scan_for_indexing: bool = True
    ai_external_processing_approved: bool = False
    ai_request_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    ai_max_retries: int = Field(default=2, ge=0, le=5)
    document_storage_root: str = "var/documents"
    storage_provider: str = "local"
    ocr_provider: str = "none"
    tesseract_cmd: str | None = None
    tesseract_data_dir: str | None = None
    tts_provider: str = "none"
    payment_provider: str = "none"
    email_provider: str = "none"
    email_smtp_host: str | None = None
    email_smtp_port: int = Field(default=587, ge=1, le=65535)
    email_smtp_username: str | None = None
    email_smtp_password: str | None = None
    email_from_address: str | None = None
    email_smtp_starttls: bool = True
    email_timeout_seconds: float = Field(default=20.0, gt=0, le=120)

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.app_cors_origins.split(",") if origin.strip()]

    @model_validator(mode="after")
    def validate_production_security(self) -> "Settings":
        environment = self.app_env.strip().lower()
        embedding_provider = self.ai_embedding_provider.strip().lower()
        problems = []
        if embedding_provider == "local_hash" and environment not in {"test", "testing"}:
            problems.append("AI_EMBEDDING_PROVIDER=local_hash is only permitted in tests")
        if environment not in {"prod", "production"}:
            if problems:
                raise ValueError("; ".join(problems))
            return self

        if len(self.jwt_secret_key) < 32 or self.jwt_secret_key == "change-me-before-production":
            problems.append("JWT_SECRET_KEY must be replaced with at least 32 characters")
        if not self.auth_cookie_secure:
            problems.append("AUTH_COOKIE_SECURE must be true")
        if not self.cors_origins or any(
            origin == "*" or not origin.lower().startswith("https://")
            for origin in self.cors_origins
        ):
            problems.append("APP_CORS_ORIGINS must contain only explicit HTTPS origins")
        if embedding_provider == "local_hash":
            problems.append("AI_EMBEDDING_PROVIDER=local_hash is not permitted in production")
        if self.ai_embedding_dimensions != 384:
            problems.append("AI_EMBEDDING_DIMENSIONS must match the 384-dimensional vector schema")
        if problems:
            raise ValueError("Unsafe production configuration: " + "; ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
