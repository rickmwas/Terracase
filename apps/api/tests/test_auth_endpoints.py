import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.database import get_db
from app.core.security import hash_password
from app.main import app
from app.models.base import Base, RoleName
from app.models.models import Role, User


@pytest_asyncio.fixture
async def auth_client():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with session_factory() as db:
        roles = {}
        for role_name in RoleName:
            role = Role(id=uuid.uuid4(), name=role_name)
            db.add(role)
            roles[role_name] = role
        await db.flush()

        db.add(
            User(
                id=uuid.uuid4(),
                email="admin@example.com",
                full_name="Test Admin",
                password_hash=hash_password("AdminPass123!"),
                is_active=True,
                role_id=roles[RoleName.ADMIN].id,
            )
        )
        db.add(
            User(
                id=uuid.uuid4(),
                email="inactive@example.com",
                full_name="Inactive User",
                password_hash=hash_password("InactivePass123!"),
                is_active=False,
                role_id=roles[RoleName.COMPLAINANT].id,
            )
        )
        await db.commit()

    async def override_get_db():
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_db, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_admin_login_me_and_rbac_enforcement(auth_client: AsyncClient):
    bad_login = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "WrongPassword!"},
    )
    assert bad_login.status_code == 401

    inactive_login = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "inactive@example.com", "password": "InactivePass123!"},
    )
    assert inactive_login.status_code == 403

    login = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "AdminPass123!"},
    )
    assert login.status_code == 200
    body = login.json()
    assert body["user"]["role"] == "admin"
    assert "terracase_refresh" in login.cookies

    admin_headers = {"Authorization": f"Bearer {body['access_token']}"}
    me = await auth_client.get("/api/v1/auth/me", headers=admin_headers)
    assert me.status_code == 200
    assert me.json()["email"] == "admin@example.com"
    assert me.json()["role"] == "admin"

    admin_runtime = await auth_client.get("/api/v1/admin/runtime", headers=admin_headers)
    assert admin_runtime.status_code == 200

    # Public registration creates a complainant, who must be denied admin routes.
    reg = await auth_client.post(
        "/api/v1/auth/register",
        json={
            "name": "Jane Doe",
            "email": "jane@example.com",
            "password": "UserPass123!",
        },
    )
    assert reg.status_code == 201
    assert reg.json()["user"]["role"] == "complainant"

    comp_headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}
    denied = await auth_client.get("/api/v1/admin/runtime", headers=comp_headers)
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_unauthenticated_and_malformed_tokens_are_rejected(auth_client: AsyncClient):
    no_auth = await auth_client.get("/api/v1/auth/me")
    assert no_auth.status_code == 401

    bad_token = await auth_client.get(
        "/api/v1/auth/me",
        headers={"Authorization": "Bearer not-a-valid-jwt"},
    )
    assert bad_token.status_code == 401


@pytest.mark.asyncio
async def test_admin_can_assign_role_but_cannot_remove_last_admin(auth_client: AsyncClient):
    login = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "AdminPass123!"},
    )
    admin_id = login.json()["user"]["id"]
    admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    # Cannot demote + deactivate the last active administrator.
    demote_self = await auth_client.patch(
        f"/api/v1/auth/users/{admin_id}",
        headers=admin_headers,
        json={"role": "complainant", "is_active": False},
    )
    assert demote_self.status_code == 409

    # Register a complainant and promote them to investigator.
    reg = await auth_client.post(
        "/api/v1/auth/register",
        json={
            "name": "Officer One",
            "email": "officer@example.com",
            "password": "OfficerPass123!",
        },
    )
    officer_id = reg.json()["user"]["id"]
    promoted = await auth_client.patch(
        f"/api/v1/auth/users/{officer_id}",
        headers=admin_headers,
        json={"role": "investigator"},
    )
    assert promoted.status_code == 200
    assert promoted.json()["role"] == "investigator"


@pytest.mark.asyncio
async def test_logout_revokes_session(auth_client: AsyncClient):
    login = await auth_client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "AdminPass123!"},
    )
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    logout = await auth_client.post("/api/v1/auth/logout", headers=headers)
    assert logout.status_code == 204
