# TerraCase AI Architecture — Existing Architecture Assessment

**Assessment Date:** 2026-12-07  
**Scope:** Evidence-based reconnaissance of `c:\Users\rickm\Downloads\Terracase` against the proposed production AI architecture.  
**Rule:** Every statement below distinguishes **Verified Existing Functionality** (observed directly in source code) from **Documented-Only / Stale Claims** and **Proposed Functionality**.

---

## 1. Executive Summary

TerraCase is a FastAPI + async SQLAlchemy 2.0 + PostgreSQL 16 + Next.js 16 case management system for the Advocates Complaints Commission (ACC). The codebase is well-structured and already includes several capabilities that [docs/production-readiness-plan.md](../production-readiness-plan.md) lists as unimplemented (notably a PostgreSQL-backed background worker, PyMuPDF/Tesseract/python-docx document extraction, SMTP email delivery, production startup config validation, and GitHub Actions CI).

However, **significant gaps block production AI, RAG, and Voice deployment**:
1. **Redis is provisioned but completely unused** (`worker.py` polls PostgreSQL every 2 seconds; rate limiting is in-memory per-process).
2. **PostgreSQL lacks `pgvector`** (`postgres:16-alpine` image; no vector or FTS indexing).
3. **Document ingestion is flat and unverified**: no magic-byte validation, no malware scanner (`malware_scan_status` stays `"pending"`), local disk storage (`var/documents`), and `extracted_text` discards page numbers and bounding/character offsets.
4. **Security & concurrency gaps**: missing partial unique indexes for active investigator assignment and accepted settlements, `investigations.py` accepts `case_id: str` instead of `UUID`, `AuditLog` before/after columns are never populated, document downloads are unaudited, and there is no service-to-service authentication.
5. **No AI Control Plane or Voice Runtime**: `services/ai.py` only performs synchronous complaint completeness assessment (`StructuredAssessment`), and there is no LiveKit/SIP voice runtime.

---

## 2. Verified Existing Functionality vs. Documented-Only / Gaps

| Area | Verified Existing Functionality (Code Evidence) | Documented-Only / Stale / Missing |
|---|---|---|
| **Core API** | FastAPI app (`apps/api/app/main.py`) with 12 routers under `/api/v1`: `health`, `auth`, `complaints`, `registry`, `cases`, `investigations`, `adr`, `finance`, `advocates`, `notifications`, `reports`, `admin`. | OpenAPI `BearerAuth` security scheme is not wired globally (`get_current_user` reads `Authorization` header manually in `auth.py:75`). |
| **Database & Migrations** | Async SQLAlchemy 2.0 (`apps/api/app/core/database.py`), 30+ models in `apps/api/app/models/models.py`, Alembic head `20261205_0007` (`apps/api/migrations/versions/`). | `pgvector` extension, `tsvector` FTS columns, `document_chunks`, `voice_call_logs`, and AI control plane tables do not exist. |
| **Auth & Sessions** | Argon2 password hashing (`core/security.py`), HS256 JWT access tokens, HttpOnly `SameSite=strict` refresh cookie (`terracase_refresh`) with `AuthSession` DB rotation (`routes/auth.py`). `get_current_user` parses `UUID(str(payload.get("sub", "")))` (`auth.py:87`). | `POST /api/v1/auth/password/forgot` creates `PasswordResetToken` but **never sends an email**. No access-token revocation (`jti`), no explicit CSRF/Origin check on `/refresh`, no service-to-service auth. |
| **Config Hardening** | `Settings.validate_production_security` (`core/config.py:51-68`) rejects default/short `JWT_SECRET_KEY`, `AUTH_COOKIE_SECURE=false`, and non-HTTPS `APP_CORS_ORIGINS` when `APP_ENV` is `prod`/`production`. | No validation for `AI_EXTERNAL_PROCESSING_APPROVED`, storage provider, or service-to-service secrets. |
| **Rate Limiting** | `AuthenticationRateLimiter` (`core/rate_limit.py`) limits `/api/v1/auth` POST/PUT/PATCH to 10 req/60s. | In-memory `defaultdict(deque)` per process; ineffective across multiple workers and trusts `request.client.host` without proxy handling. |
| **Authorization (RBAC & ACL)** | 8 roles in `RoleName` (`models/base.py`). `require_case_access` (`services/case_access.py`) enforces case-level access for `INVESTIGATOR`, `ADR_OFFICER`, `ADVOCATE`. `complaints.py` enforces `complainant_id == user.id`. | `finance.py` has role-wide access only; `FINANCE_OFFICER` is allowed in `GET /cases` (`cases.py:82`) but blocked in `require_case_access`; `investigations.py` uses `case_id: str` instead of `UUID`; `reports.py` `/overview` does not net refunds. |
| **Background Worker** | `apps/api/app/worker.py` polls `background_jobs` using `SELECT ... FOR UPDATE SKIP LOCKED`, `MAX_JOB_ATTEMPTS=3`, exponential backoff (`next_attempt_at`). Handles `document_extract`, `tts_briefing`, `email_notification`. | **Redis is unused** (`redis` is not in `requirements.txt`). No `worker` service in `docker-compose.yml`. No stale-lock lease recovery (`locked_at`), no graceful shutdown, and `tts_briefing` uses Windows-only `pyttsx3` (`sapi5`). |
| **Document Pipeline** | `services/documents.py` extracts `text/plain`, PDF (`pymupdf`), scanned PDF/JPEG/PNG OCR (`pytesseract`), and `.docx` (`python-docx`) with page/pixel/char caps. | `LocalDocumentStorage` (`var/documents`) only; no S3/MinIO adapter; no magic-byte check; `malware_scan_status` is never updated; `extracted_text` has no page numbers or chunking. |
| **AI & RAG** | `services/ai.py` defines `AssessmentProvider` with `OpenAIAssessmentProvider` and `GeminiAssessmentProvider`, gated by `AI_EXTERNAL_PROCESSING_APPROVED=false`. Used in `POST /complaints/{id}/assess`. | `ComplaintAiTriage` model (`models.py:427`) is unused. `CaseBriefing` (`investigations.py:156`) is string concatenation, not AI. Zero RAG, embeddings, or institutional corpus. |
| **Email & Notifications** | `services/email.py` implements `SMTPEmailProvider`; `notifications.py` supports `/retry` via `BackgroundJob`. | No SMS/WhatsApp/Voice adapters; `forgot_password` does not use email worker. |
| **Frontend (`apps/web`)** | Next.js 16 App Router + React 19 + TypeScript with pages for all 8 roles, auth flows, notifications, and reports (`apps/web/src/app/`). | No AI citation viewer, no briefing/RAG review UI, no AI approval queue UI, no voice call log/callback UI. |
| **CI/CD** | `.github/workflows/ci.yml` runs `alembic upgrade head` + `alembic check` on Postgres 16, `pytest -q`, and web lint/test/typecheck/build. | `pytest -q` runs against in-memory SQLite (`tests/conftest.py`), not PostgreSQL; no Playwright E2E tests. |

---

## 3. Existing Component Inventory & File Map

- **API Entry & Middleware:** [apps/api/app/main.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/main.py)
- **Configuration:** [apps/api/app/core/config.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/core/config.py)
- **Database & Models:** [apps/api/app/core/database.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/core/database.py), [apps/api/app/models/base.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/models/base.py), [apps/api/app/models/models.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/models/models.py)
- **Security & Access:** [apps/api/app/core/security.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/core/security.py), [apps/api/app/core/rbac.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/core/rbac.py), [apps/api/app/core/rate_limit.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/core/rate_limit.py), [apps/api/app/services/case_access.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/services/case_access.py)
- **Worker & Services:** [apps/api/app/worker.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/worker.py), [apps/api/app/services/ai.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/services/ai.py), [apps/api/app/services/documents.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/services/documents.py), [apps/api/app/services/storage.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/services/storage.py), [apps/api/app/services/email.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/services/email.py)
- **Infrastructure & CI:** [docker-compose.yml](file:///c:/Users/rickm/Downloads/Terracase/docker-compose.yml), [.github/workflows/ci.yml](file:///c:/Users/rickm/Downloads/Terracase/.github/workflows/ci.yml), [apps/api/requirements.txt](file:///c:/Users/rickm/Downloads/Terracase/apps/api/requirements.txt)
