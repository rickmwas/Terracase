# TerraCase AI Architecture — Security & Permissions

**Status:** Security Audit & Target Controls  
**Regulatory Context:** Kenya Data Protection Act (2019), Advocates Act (Cap. 16), ACC confidentiality boundaries.

---

## 1. Record-Level Authorization Audit (Current Codebase)

| Module / Route File | Verified Current Behavior | Identified Gaps | Required Fix |
|---|---|---|---|
| **Complaints** (`routes/complaints.py`) | `get_owned_complaint` enforces `complaint.complainant_id == user.id` for all complainant endpoints. | None for complainants; `upload_document` trusts client `file.content_type` without magic-byte check. | Validate magic bytes (`python-magic` / header inspection) and enforce `malware_scan_status == "clean"` before extraction/download. |
| **Registry** (`routes/registry.py`) | `require_registry` restricts to `REGISTRY_OFFICER`, `ADMIN`. | `register_case` relies on `generate_case_reference()` without sequence lock; otherwise solid. | Use DB sequence or retry on reference collision. |
| **Cases** (`routes/cases.py`) | `list_cases` filters by assignment/access/referral. `require_case_access` (`services/case_access.py`) checks assignment for `INVESTIGATOR`, `ADR_OFFICER` (read), `ADVOCATE` (read). | 1. `FINANCE_OFFICER` is allowed in `list_cases` (`cases.py:82`) but denied in `require_case_access` (`case_access.py:16-51`).<br>2. `assign_case` locks `CaseAssignment` rows (`cases.py:218`), NOT the parent `Case` row, allowing race conditions on unassigned cases. | 1. Clarify `FINANCE_OFFICER` read scope in `require_case_access`.<br>2. Lock `Case` row (`with_for_update()`) in `assign_case` + add partial unique index. |
| **Investigations** (`routes/investigations.py`) | Calls `require_case_access(..., write=True)` and `require_investigator`. `approve_briefing` enforces two-person rule (`briefing.created_by_id != user.id`). | `case_id: str` and `briefing_id: str` (`investigations.py:45,225,249,293,323`) are `str` instead of `UUID`, risking 500 `DataError` on PostgreSQL with `asyncpg`. | Change path params to `UUID`. |
| **ADR** (`routes/adr.py`) | `require_referral_view_access` scopes to `ADMIN`, `REGISTRY_OFFICER`, assigned `ADR_OFFICER`, owning `COMPLAINANT`, active `ADVOCATE`. Consent requires both parties. | No partial unique index preventing concurrent `"accepted"` settlements per referral. | Add partial unique index on `settlement_agreements (referral_id) WHERE status = 'accepted'`. |
| **Advocates** (`routes/advocates.py`) | `advocate_cases`, `submit_response`, `list_responses` check `AdvocateCaseAccess.active == True`. | Advocates cannot view permitted complaint summary or requested case documents (`require_evidence_access` excludes `ADVOCATE`). | Add scoped advocate read endpoints for non-internal complaint/document views if required by workflow. |
| **Finance** (`routes/finance.py`) | `require_finance_role` restricts to `ADMIN`, `FINANCE_OFFICER` (role-wide). | No case-level scoping (all finance officers see all cases); `reports.py:overview` sums `FinancialTransaction.amount` without netting `refund` vs `payment`. | Fix `reports.py` aggregation to net refunds; decide if finance officers require regional/case scoping. |
| **Admin & Notifications** (`routes/admin.py`, `routes/notifications.py`) | `admin.py` requires `ADMIN`. `notifications.py` scopes reads/mark-read to `user.id`; `/retry` requires `ADMIN`. | None on RBAC; `forgot_password` in `auth.py` does not send reset emails. | Enqueue `email_notification` or dedicated reset email job in `forgot_password`. |

---

## 2. Database-Level Access & PostgreSQL Compatibility

1. **PostgreSQL Dialect & Test Parity:**
   - `apps/api/tests/conftest.py` runs `pytest` against `sqlite+aiosqlite:///:memory:`. SQLite ignores `Enum` constraints, `FOR UPDATE SKIP LOCKED`, `UUID` strict typing, `tsvector`, and `pgvector`.
   - **Action:** Run CI `pytest` against the PostgreSQL 16 (`pgvector/pgvector:pg16`) service container already partially configured in `.github/workflows/ci.yml`.
2. **Database Role Separation (Least Privilege):**
   - Currently, `apps/api` and `worker` share the `terracase` superuser/owner role.
   - **Target:** Separate `terracase_migrator` (DDL owner, used only by Alembic) from `terracase_app` (DML-only on domain tables, `INSERT`-only on `audit_logs` enforced by `BEFORE UPDATE OR DELETE` trigger).
   - **LLMs / Voice Runtime:** **Zero direct DB credentials.** They interact strictly via FastAPI internal endpoints.
3. **Row-Level / Query-Level AI Isolation:**
   - Every RAG query against `document_chunks` MUST:
     1. Authenticate the caller (`User` or `ServicePrincipal` acting on behalf of a verified `User` / verified `VoiceCallSession`).
     2. Compute `permitted_case_ids` via `require_case_access` / ownership SQL.
     3. Pass `WHERE case_id = ANY(:permitted_case_ids) AND is_active = true` directly in the SQL query.
     4. Never allow cross-case comparison unless the caller is authorized for *all* compared `case_id`s.

---

## 3. Production Authentication, Session & Service-to-Service Controls

1. **Distributed Rate Limiting:**
   - Replace in-memory `AuthenticationRateLimiter` (`apps/api/app/core/rate_limit.py`) with a **Redis-backed sliding-window/token-bucket limiter** keyed by trusted client IP (`X-Forwarded-For` parsed only from trusted reverse proxies) + endpoint + email/account identifier.
2. **Session & CSRF Hardening:**
   - Add explicit `Origin` / `Referer` validation on cookie-authenticated endpoints (`POST /api/v1/auth/refresh`, `POST /api/v1/auth/logout`).
   - Add `HTTPBearer` OpenAPI security scheme so `/docs` and client SDKs accurately represent auth.
3. **Service-to-Service Authentication (`apps/voice` -> `apps/api`):**
   - Introduce `ServicePrincipal` identities (`livekit-voice-agent`, `rag-worker`) authenticating with short-lived **EdDSA/RS256 or HMAC-signed scoped JWTs** (with `aud="terracase-internal"`, `sub=service_name`, `scopes=[...]`, `jti`, 5-minute TTL) or mTLS + service token.
   - Internal endpoints (`/api/v1/internal/voice/...`) reject user JWTs and reject service JWTs lacking the exact required scope.
4. **External AI & Credential Hygiene:**
   - Keep `AI_EXTERNAL_PROCESSING_APPROVED=false` by default (`core/config.py:26`).
   - Enforce PII redaction (names, ID numbers, phone numbers, emails) before any external LLM/STT/TTS call, or route sensitive case evidence exclusively to self-hosted/VPC models.
   - Never log raw JWTs, API keys, OTPs, or unredacted PII in application logs or `ai_action_requests` prompts.

---

## 4. Audit Coverage & Action Policy Matrix

### 4.1 Audit Gaps to Close
- Populate `AuditLog.previous_values`, `AuditLog.new_values`, and `AuditLog.metadata_json` on state-changing mutations (`auth.py:record_audit` currently leaves all three `None`).
- Audit all sensitive reads/downloads: `GET /complaints/{id}/documents/{doc_id}`, `GET /complaints/{id}/documents/{doc_id}/text`, `GET /cases/{id}/documents/{doc_id}`, `GET /cases/{id}/investigation/briefings/{id}/audio/file`, and all RAG retrieval queries (`rag_query_executed` with `case_ids` and `chunk_ids` accessed).

### 4.2 AI Action Policy Matrix

| Tier | Policy | Examples | Enforcement |
|---|---|---|---|
| **Tier 1: Autonomous** | Execute without human pre-approval; full audit + `verified=False` on drafts | RAG Q&A with citations, complaint completeness pre-check, inbound voice status lookup (after OTP), draft `ComplaintResponse` / `VoiceCallbackRequest` | `ai_policy.py` verifies scope & `idempotency_key` |
| **Tier 2: Approval-Gated** | Create `AIActionRequest (pending_approval)`; execute only after human officer approval | Outbound voice reminder batch, SMS/email outreach, AI-drafted `CaseBriefing` (requires Registry approval per two-person rule) | `POST /api/v1/ai/actions/{id}/approve` |
| **Tier 3: Prohibited** | **Hard-blocked** at API & tool-router level; cannot be invoked by any AI or voice agent | Accept/reject/out-of-scope complaint, register case, assign investigator, record ADR outcome, approve settlement, record/reconcile financial transaction | Tool router raises `403` + logs `ai_policy_violation` |
