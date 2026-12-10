from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from jose import JWTError, jwt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import get_settings
from app.core.database import get_db
from app.core.security import (
    create_access_token,
    create_refresh_token,
    create_reset_token,
    hash_password,
    token_hash,
    verify_password,
)
from app.models.base import RoleName
from app.models.models import AuditLog, AuthSession, PasswordResetToken, Role, User
from app.schemas.auth import (
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    RegisterRequest,
    ResetPasswordRequest,
    TokenResponse,
    UpdateUserRequest,
    UserResponse,
)

router = APIRouter(prefix="/auth", tags=["Authentication"])
settings = get_settings()


def _verify_same_origin(request: Request) -> None:
    """
    Reject cookie-authenticated POST requests whose Origin header points to a
    domain not in APP_CORS_ORIGINS.

    Rules:
    - If the request carries no Origin header (e.g. a same-origin browser
      request or a server-side call) we allow it, because there is nothing to
      validate and browsers always attach Origin on cross-origin requests.
    - If Origin is present and does not match any allowed origin (prefix
      match after stripping trailing slashes) we return 403.
    """
    origin = request.headers.get("origin")
    if not origin:
        return
    allowed = {o.rstrip("/").lower() for o in settings.cors_origins}
    if origin.rstrip("/").lower() not in allowed:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Request origin is not permitted",
        )


def user_response(user: User) -> UserResponse:
    return UserResponse(
        id=str(user.id),
        name=user.full_name,
        email=user.email,
        role=user.role.name.value,
        is_active=user.is_active,
        created_at=user.created_at.isoformat(),
    )


async def record_audit(db: AsyncSession, action: str, actor_id, request: Request, resource_id: str | None = None):
    if action.startswith(("complaint_", "account_", "login_", "logout", "password_", "role_")):
        resource_type = "user" if not action.startswith("complaint_") else "complaint"
    elif action.startswith(("case_", "investigation_", "evidence_", "advocate_", "adr_", "settlement_")):
        resource_type = "case"
    elif action.startswith(("financial_", "instalment_")):
        resource_type = "financial_transaction"
    elif action.startswith("notification_"):
        resource_type = "notification"
    else:
        resource_type = "resource"
    db.add(AuditLog(
        actor_id=actor_id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        ip_address=request.client.host if request.client else None,
        request_id=request.headers.get("x-request-id", "")[:100] or None,
    ))
    await db.flush()


async def get_current_user(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> User:
    authorization = request.headers.get("authorization")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    try:
        payload = jwt.decode(
            authorization.split(" ", 1)[1],
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
        )
    except JWTError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired access token") from exc
    try:
        user_id = UUID(str(payload.get("sub", "")))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired access token") from exc
    result = await db.execute(
        select(User).options(selectinload(User.role)).where(User.id == user_id)
    )
    user = result.scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Inactive or unavailable account")
    return user


async def require_admin(user: Annotated[User, Depends(get_current_user)]) -> User:
    if user.role.name != RoleName.ADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")
    return user


def set_refresh_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.auth_cookie_name,
        value=token,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite="strict",
        max_age=settings.refresh_token_expire_days * 86400,
        path="/api/v1/auth",
    )


async def issue_auth(db: AsyncSession, user: User) -> tuple[str, str]:
    access_token = create_access_token(str(user.id), user.role.name.value)
    refresh_token = create_refresh_token()
    db.add(AuthSession(
        user_id=user.id,
        token_hash=token_hash(refresh_token),
        expires_at=datetime.now(timezone.utc) + timedelta(days=settings.refresh_token_expire_days),
    ))
    await db.flush()
    return access_token, refresh_token


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=TokenResponse)
async def register(payload: RegisterRequest, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    existing = await db.execute(select(User).where(func.lower(User.email) == payload.email.lower()))
    if existing.scalar_one_or_none():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with this email already exists")
    role_result = await db.execute(select(Role).where(Role.name == RoleName.COMPLAINANT))
    role = role_result.scalar_one_or_none()
    if role is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Registration is temporarily unavailable")
    user = User(email=payload.email.lower(), full_name=payload.name.strip(), password_hash=hash_password(payload.password), role_id=role.id)
    db.add(user)
    await db.flush()
    await record_audit(db, "account_created", user.id, request, str(user.id))
    await db.commit()
    await db.refresh(user)
    user.role = role
    access_token, refresh_token = await issue_auth(db, user)
    await db.commit()
    set_refresh_cookie(response, refresh_token)
    return TokenResponse(access_token=access_token, user=user_response(user))


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).options(selectinload(User.role)).where(func.lower(User.email) == payload.email.lower()))
    user = result.scalar_one_or_none()
    if not user or not verify_password(payload.password, user.password_hash):
        await record_audit(db, "login_failed", None, request)
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    if not user.is_active:
        await record_audit(db, "login_rejected_inactive", user.id, request, str(user.id))
        await db.commit()
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is inactive")
    access_token, refresh_token = await issue_auth(db, user)
    await record_audit(db, "login_success", user.id, request, str(user.id))
    await db.commit()
    set_refresh_cookie(response, refresh_token)
    return TokenResponse(access_token=access_token, user=user_response(user))


@router.get("/me", response_model=UserResponse)
async def me(user: Annotated[User, Depends(get_current_user)]):
    return user_response(user)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(request: Request, response: Response, db: AsyncSession = Depends(get_db)):
    _verify_same_origin(request)
    refresh_token = request.cookies.get(settings.auth_cookie_name)
    if not refresh_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh session required")
    digest = token_hash(refresh_token)
    result = await db.execute(select(AuthSession).where(AuthSession.token_hash == digest))
    session = result.scalar_one_or_none()
    if not session or session.revoked_at or (
        session.expires_at.replace(tzinfo=timezone.utc)
        if session.expires_at.tzinfo is None
        else session.expires_at
    ) <= datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh session is invalid")
    user = await db.get(User, session.user_id)
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account unavailable")
    await db.refresh(user, attribute_names=["role"])
    session.revoked_at = datetime.now(timezone.utc)
    access_token, new_refresh = await issue_auth(db, user)
    session.replaced_by_hash = token_hash(new_refresh)
    await record_audit(db, "refresh_token_rotated", user.id, request, str(user.id))
    await db.commit()
    set_refresh_cookie(response, new_refresh)
    return TokenResponse(access_token=access_token, user=user_response(user))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, user: Annotated[User, Depends(get_current_user)], db: AsyncSession = Depends(get_db)):
    _verify_same_origin(request)
    refresh_token = request.cookies.get(settings.auth_cookie_name)
    if refresh_token:
        digest = token_hash(refresh_token)
        session = await db.scalar(select(AuthSession).where(AuthSession.token_hash == digest))
        if session:
            session.revoked_at = datetime.now(timezone.utc)
    await record_audit(db, "logout", user.id, request, str(user.id))
    await db.commit()
    response.delete_cookie(settings.auth_cookie_name, path="/api/v1/auth")
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.post("/password/change", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(payload: ChangePasswordRequest, request: Request, user: Annotated[User, Depends(get_current_user)], db: AsyncSession = Depends(get_db)):
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")
    user.password_hash = hash_password(payload.new_password)
    session_result = await db.execute(
        select(AuthSession).where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
        )
    )
    sessions = session_result.scalars().all()
    for session in sessions:
        session.revoked_at = datetime.now(timezone.utc)
    await record_audit(db, "password_changed", user.id, request, str(user.id))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/password/forgot", status_code=status.HTTP_202_ACCEPTED)
async def forgot_password(payload: ForgotPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    import logging
    _logger = logging.getLogger("terracase.auth")
    user = await db.scalar(select(User).where(func.lower(User.email) == payload.email.lower()))
    if user:
        raw_token = create_reset_token()
        db.add(PasswordResetToken(
            user_id=user.id,
            token_hash=token_hash(raw_token),
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=settings.password_reset_expire_minutes),
        ))
        await record_audit(db, "password_reset_requested", user.id, request, str(user.id))
        await db.commit()
        # Build the reset URL — use the first configured CORS origin as the base URL.
        base_url = settings.cors_origins[0].rstrip("/") if settings.cors_origins else "http://localhost:3000"
        reset_url = f"{base_url}/reset-password?token={raw_token}"
        subject = "Reset your TerraCase password"
        body = (
            f"You requested a password reset for your TerraCase account.\n\n"
            f"Click the link below to set a new password (expires in "
            f"{settings.password_reset_expire_minutes} minutes):\n\n"
            f"  {reset_url}\n\n"
            f"If you did not request this, you can safely ignore this email.\n"
        )
        if settings.email_provider.strip().lower() == "smtp":
            try:
                from app.services.email import get_email_provider, EmailDeliveryError, EmailProviderConfigurationError
                provider = get_email_provider(settings)
                await provider.send(user.email, subject, body)
            except Exception as exc:
                _logger.error(
                    "Password reset email delivery failed for user %s: %s", user.id, exc
                )
                # Do not expose delivery failure to the caller (timing/enumeration risk).
        else:
            _logger.warning(
                "Password reset token created for user %s but EMAIL_PROVIDER is not configured "
                "(currently '%s'). Set EMAIL_PROVIDER=smtp and configure SMTP settings to deliver "
                "reset emails. Reset URL (dev only): %s",
                user.id,
                settings.email_provider,
                reset_url,
            )
    return {"detail": "If the account exists, reset instructions will be sent"}


@router.post("/password/reset", status_code=status.HTTP_204_NO_CONTENT)
async def reset_password(payload: ResetPasswordRequest, request: Request, db: AsyncSession = Depends(get_db)):
    digest = token_hash(payload.token)
    reset = await db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == digest))
    if not reset or reset.used_at or reset.expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Reset link is invalid or expired")
    user = await db.get(User, reset.user_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Reset link is invalid or expired")
    user.password_hash = hash_password(payload.new_password)
    reset.used_at = datetime.now(timezone.utc)
    sessions = await db.scalars(
        select(AuthSession).where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
        )
    )
    for session in sessions:
        session.revoked_at = datetime.now(timezone.utc)
    await record_audit(db, "password_reset_completed", user.id, request, str(user.id))
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/users")
async def list_users(db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin), search: str | None = None):
    statement = select(User).options(selectinload(User.role)).order_by(User.created_at.desc())
    if search:
        term = f"%{search.strip()}%"
        statement = statement.where(func.lower(User.full_name).like(func.lower(term)) | func.lower(User.email).like(func.lower(term)))
    users = (await db.execute(statement)).scalars().all()
    return [user_response(user) for user in users]


@router.patch("/users/{user_id}", response_model=UserResponse)
async def update_user(user_id: UUID, payload: UpdateUserRequest, request: Request, db: AsyncSession = Depends(get_db), admin: User = Depends(require_admin)):
    active_admins = (
        await db.scalars(
            select(User)
            .join(Role)
            .where(Role.name == RoleName.ADMIN, User.is_active.is_(True))
            .order_by(User.id)
            .with_for_update()
        )
    ).all()
    user = await db.scalar(select(User).options(selectinload(User.role)).where(User.id == user_id))
    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    target_role_name = user.role.name
    if payload.role is not None:
        try:
            target_role_name = RoleName(payload.role)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid role") from exc
    target_is_active = payload.is_active if payload.is_active is not None else user.is_active
    removes_active_admin = (
        user.role.name == RoleName.ADMIN
        and user.is_active
        and (target_role_name != RoleName.ADMIN or not target_is_active)
    )
    if removes_active_admin:
        if len(active_admins) <= 1:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="The last active administrator cannot be demoted or deactivated")
    if payload.full_name is not None:
        user.full_name = payload.full_name.strip()
    if payload.role is not None:
        role = await db.scalar(select(Role).where(Role.name == target_role_name))
        if not role:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Role unavailable")
        user.role_id = role.id
        await db.refresh(user, attribute_names=["role"])
        await record_audit(db, "role_assigned", admin.id, request, str(user.id))
    if payload.is_active is not None:
        user.is_active = payload.is_active
        await record_audit(db, "account_activated" if payload.is_active else "account_deactivated", admin.id, request, str(user.id))
    await db.commit()
    await db.refresh(user, attribute_names=["role"])
    return user_response(user)
