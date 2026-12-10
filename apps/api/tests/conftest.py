import asyncio
import os
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.base import Base
from app.models import models  # noqa: F401

# Signal to main.py that the rate limiter should use a high test limit
os.environ.setdefault("APP_ENV", "test")


@pytest.fixture(autouse=True)
def reset_app_state():
    """
    Clear per-test shared state before each test:
    - in-process auth rate limit counters
    - dependency_overrides left by a previous fixture
    - cached OpenAPI schema
    """
    from app.main import app, auth_rate_limiter
    auth_rate_limiter.reset()
    app.dependency_overrides.clear()
    app.openapi_schema = None
    yield


@pytest_asyncio.fixture
async def db_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()
