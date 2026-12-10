from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes.auth import router as auth_router
from app.api.routes.health import router as health_router
from app.api.routes.complaints import router as complaints_router
from app.api.routes.registry import router as registry_router
from app.api.routes.cases import router as cases_router
from app.api.routes.investigations import router as investigations_router
from app.api.routes.adr import router as adr_router
from app.api.routes.finance import router as finance_router
from app.api.routes.advocates import router as advocates_router
from app.api.routes.notifications import router as notifications_router
from app.api.routes.reports import router as reports_router
from app.api.routes.admin import router as admin_router
from app.api.routes.case_ai import router as case_ai_router
from app.api.routes.control_plane import router as control_plane_router
from app.api.routes.voice import router as voice_router
from app.core.config import get_settings
from app.core.rate_limit import AuthenticationRateLimiter
from fastapi import Request

settings = get_settings()
# In test mode raise the rate limit to prevent cross-fixture interference.
_rate_limit = 200 if settings.app_env.strip().lower() in {"test", "testing"} else 10
auth_rate_limiter = AuthenticationRateLimiter(limit=_rate_limit)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def authentication_rate_limit(request: Request, call_next):
    await auth_rate_limiter.check(request)
    return await call_next(request)


# ---------------------------------------------------------------------------
# OpenAPI: inject BearerAuth security scheme so /docs shows Authorize button
# ---------------------------------------------------------------------------

from fastapi.openapi.utils import get_openapi  # noqa: E402


def _terracase_openapi() -> dict:
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=settings.app_name,
        version="0.1.0",
        routes=app.routes,
    )
    components = schema.setdefault("components", {})
    components.setdefault("securitySchemes", {})["BearerAuth"] = {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
    }
    # Attach BearerAuth to every documented operation except /health (public)
    for path, operations in schema.get("paths", {}).items():
        for method, operation in operations.items():
            if not isinstance(operation, dict):
                continue
            if path.startswith("/api/v1/health"):
                continue
            operation.setdefault("security", [{"BearerAuth": []}])
    app.openapi_schema = schema
    return schema


app.openapi = _terracase_openapi

app.include_router(health_router, prefix=settings.api_v1_prefix)
app.include_router(auth_router, prefix=settings.api_v1_prefix)
app.include_router(complaints_router, prefix=settings.api_v1_prefix)
app.include_router(registry_router, prefix=settings.api_v1_prefix)
app.include_router(cases_router, prefix=settings.api_v1_prefix)
app.include_router(investigations_router, prefix=settings.api_v1_prefix)
app.include_router(adr_router, prefix=settings.api_v1_prefix)
app.include_router(finance_router, prefix=settings.api_v1_prefix)
app.include_router(advocates_router, prefix=settings.api_v1_prefix)
app.include_router(notifications_router, prefix=settings.api_v1_prefix)
app.include_router(reports_router, prefix=settings.api_v1_prefix)
app.include_router(admin_router, prefix=settings.api_v1_prefix)
app.include_router(case_ai_router, prefix=settings.api_v1_prefix)
app.include_router(control_plane_router, prefix=settings.api_v1_prefix)
app.include_router(voice_router, prefix=settings.api_v1_prefix)
