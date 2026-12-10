# TerraCase — Current Status, Production Gap Analysis & Implementation Plan

**Last updated:** 2026-12-07  
**Assessment:** Development foundation (not yet production-ready)  
**Primary references:** [Project Audit Report](project-audit-report.md), [Architecture](architecture.md), [Security Guide](security.md), [Workflows](workflows.md)

---

## 1. Where We Are (Current Verified State)

### Local Environment & Infrastructure
- **Database & Cache:** Docker Compose PostgreSQL 16 (`terracase-postgres-1` on port `5432`) and Redis 7 (`terracase-redis-1` on port `6379`) are configured and running.
- **Schema & Migrations:** Alembic migrations are applied through `20261205_0007 (head)` on PostgreSQL.
  - Note: Fixed `20261201_0003_complaint_workflow.py` (and guarded `20261201_0004_complaint_status_enum.py`) so `ALTER TYPE complaint_status` only runs if the enum already exists on a fresh PostgreSQL database.
- **Backend API (`apps/api`):** Python 3.13 virtual environment (`apps/api/.venv`) installed and running with FastAPI + async SQLAlchemy on `http://localhost:8000`.
- **Frontend (`apps/web`):** Next.js 16 App Router + React 19 + TypeScript running on `http://localhost:3000`.
- **Admin Bootstrap:** `roles` table is seeded and an initial local development administrator (`admin@example.com`) is verified against `/api/v1/auth/login`, `/api/v1/auth/me`, and `/api/v1/admin/runtime`.

### Automated Checks Verified
| Check | Command | Result |
|---|---|---|
| Frontend unit tests | `npm test` | **5 passed**, 0 failed |
| Frontend lint | `npm run lint:web` | **Passed** (`eslint src`) |
| Frontend typecheck | `npm run typecheck:web` | **Passed** (`tsc --noEmit`) |
| Backend API tests (SQLite) | `python -m pytest -q` (in `apps/api`) | **35 passed**, 2 skipped |

### What Works vs. What Is Partial
- **Working slices:** Argon2 password hashing, JWT access tokens + HttpOnly refresh cookie rotation, public complainant registration, role-based route guards (`require_roles`), complaint submission, plain-text (`text/plain`) extraction, basic case assignment/history, manual financial transaction idempotency/obligation caps, and two-party ADR consent.
- **Not yet production-ready:** Record-level authorization in several modules, concurrency/DB invariants, background job execution (Redis is unconsumed), PDF/image OCR, malware scanning, email/SMS/payment integrations, full end-to-end PostgreSQL/browser tests, and CI/CD.

---

## 2. What Is Remaining for Production

### Phase 1 — Security, Authorization & Data Integrity (Blockers)
1. **Record-level authorization across all modules:**
   - Scope `finance`, `adr`, `advocate`, `cases`, and `complaints` endpoints to assigned/owned records rather than relying solely on role-wide checks.
2. **Database-enforced invariants & concurrency safety:**
   - Enforce **one active investigator per case** at the DB level (partial unique index) and lock the parent `Case` row during reassignment.
   - Enforce **one accepted settlement agreement per ADR referral** at the DB level to prevent duplicate obligations.
3. **Authentication & session hardening:**
   - Normalize string-to-`UUID` parsing in `get_current_user` (`apps/api/app/api/routes/auth.py` line 87 uses `User.id == payload["sub"]` as a `str`, which raises `AttributeError` on SQLite and should use `UUID(payload["sub"])`).
   - Reject default/placeholder `JWT_SECRET_KEY` and `AUTH_COOKIE_SECURE=false` on startup when `APP_ENV=production`.
   - Implement real password-reset token delivery (email/notification) instead of storing an undelivered token.
   - Replace the in-memory, process-local rate limiter (`apps/api/app/core/rate_limit.py`) with a Redis-backed distributed limiter.
   - Evaluate explicit CSRF protection / origin validation for cookie-authenticated endpoints (`/api/v1/auth/refresh`, `/api/v1/auth/logout`).
4. **File upload security & private storage:**
   - Replace local `var/documents` storage with private, encrypted object storage (S3-compatible / GCS / MinIO).
   - Validate file signatures (magic bytes) rather than trusting request MIME types.
   - Integrate malware scanning before marking documents clean/accessible.
5. **Audit trail completeness:**
   - Populate before/after metadata on mutations, audit sensitive document downloads/reads, and enforce append-only audit log protections.

### Phase 2 — Operational Integrations & Background Workers
1. **Background worker (Redis):**
   - Wire Redis into a task worker (e.g., ARQ, Celery, or Dramatiq) so queued jobs in the `background_jobs` table actually execute with retries and dead-letter handling.
2. **Document processing & OCR:**
   - Extend extraction beyond UTF-8 `text/plain` to PDF text extraction (`pymupdf`) and scanned PDF/image OCR (`pytesseract`) executed asynchronously in the worker.
3. **Notifications & external communications:**
   - Implement an operational email/SMS provider adapter and connect `/api/v1/notifications/{id}/retry` to the worker.
4. **Audio briefings (TTS):**
   - Connect the queued TTS briefing requests to an executing TTS worker and add a secure audio playback/download endpoint.
5. **Payment integrations:**
   - If online payments are required, add payment gateway adapters, webhook verification, and automated receipt/reconciliation flows.

### Phase 3 — Incomplete Domain Workflows & API Contracts
1. **Advocate portal:** Expose authorized complaint details, evidence metadata/downloads, and requested-document upload/read workflows.
2. **ADR portal:** Add read/list endpoints for ADR sessions and agreements so history persists across page reloads.
3. **Investigator portal:** Add structured findings/recommendations and interview record workflows.
4. **Complainant portal:** Expose safe status history, document listing, and permitted financial views without leaking internal notes.
5. **Reporting & OpenAPI:**
   - Fix `/api/v1/reports/overview` financial aggregations to properly net refunds and separate transaction types.
   - Add OpenAPI `securitySchemes` (`BearerAuth`) and standardize pagination/error schemas across endpoints.

### Phase 4 — Testing, DevOps & Release Readiness
1. **PostgreSQL & E2E test coverage:**
   - Run the API test suite against PostgreSQL (not just SQLite) to catch dialect/enum/UUID/concurrency issues early.
   - Add Playwright (or equivalent) authenticated end-to-end tests covering the full complaint → registry → investigation → advocate → ADR → finance lifecycle.
2. **Containerization & Deployment:**
   - Add `web` and `worker` services to `docker-compose.yml` (or production deployment manifests) with healthchecks and non-root users.
3. **CI/CD & Branch Protection:**
   - Add GitHub Actions workflows for `pytest`, `alembic check`, `npm test`, `npm run lint:web`, `npm run typecheck:web`, and `npm run build:web`.
   - Enforce PR reviews and status checks on `main`.

---

## 3. How to Execute What Is Remaining (Step-by-Step)

### Step 1: Lock Down Auth, UUIDs, and DB Invariants
1. **Fix `UUID` parsing in `apps/api/app/api/routes/auth.py`:**
   - Parse `UUID(payload["sub"])` in `get_current_user` (and return `401` on invalid UUID).
2. **Add production startup validation in `apps/api/app/core/config.py` / `main.py`:**
   - On startup, if `APP_ENV == "production"`, raise a fatal error if `JWT_SECRET_KEY` is still the example value or `AUTH_COOKIE_SECURE` is `False`.
3. **Add Alembic migrations for DB invariants:**
   - Partial unique index on `case_assignments (case_id)` where `is_active = true` (one active investigator per case).
   - Unique index on `adr_agreements (referral_id)` where `status = 'accepted'` (one accepted agreement per referral).
4. **Add record-level authorization helpers:**
   - Create reusable dependencies (e.g., `require_case_access(case_id, user, db)`) that verify assignment/ownership for investigators, advocates, ADR officers, and finance officers.

### Step 2: Stand Up the Redis Worker & Document Pipeline
1. **Choose a lightweight async worker** (e.g., `arq` or `celery` with Redis) that shares `apps/api/app` models and settings.
2. **Move slow/external operations into jobs:**
   - Document scanning + PDF/image OCR text extraction.
   - Email/SMS notification delivery + password-reset emails.
   - TTS audio briefing generation.
   - AI triage/assessment calls.
3. **Add `worker` service to `docker-compose.yml`** so local development and staging match production topology.

### Step 3: Complete Missing Endpoints & Frontend Integration
1. Add missing read/list routes for ADR sessions/agreements, advocate complaint/evidence access, and complainant document listing.
2. Add `HTTPBearer` security scheme to FastAPI OpenAPI configuration so `/docs` and generated clients reflect auth requirements.
3. Add Playwright E2E tests that spin up Postgres, run `alembic upgrade head`, bootstrap an admin, and exercise all 8 roles through the Next.js UI.

### Step 4: Set Up CI/CD
1. Create `.github/workflows/ci.yml` running:
   - Backend: `pytest -q` (against a Postgres service container) + `alembic check`.
   - Frontend: `npm test`, `npm run lint:web`, `npm run typecheck:web`, `npm run build:web`.
2. Re-enable GitHub branch protection on `main` requiring CI pass + code-owner review.

---

## 4. AI & RAG Architecture Plan

### Current AI State
`apps/api/app/services/ai.py` defines `StructuredAssessment` and `AssessmentProvider`, with OpenAI and Gemini adapters gated behind `AI_EXTERNAL_PROCESSING_APPROVED=false`. There is currently no text chunking, embedding generation, or vector retrieval.

### Recommended Two-Corpus RAG Design

Split RAG into **two strictly separated corpora** so institutional legal knowledge never mixes with confidential case evidence:

| Corpus | Contents | Access Scope | Purpose |
|---|---|---|---|
| **1. Institutional Legal Corpus** | *Advocates Act (Cap. 16)*, ACC procedural rules, jurisdiction guidelines, fee/taxation schedules, anonymized precedent summaries | Shared across authorized staff (Registry, Investigator, ADR) | Ground triage/jurisdiction checks (`jurisdiction_concern`), generate statutory `clarification_questions`, and cite rules in briefings |
| **2. Per-Case Evidence Corpus** | OCR/extracted text chunks from uploaded complaints, pleadings, retainer agreements, correspondence, and advocate responses | **Strictly scoped** to `complaint_id` / `case_id` after backend ACL check | Cross-document Q&A, source-linked chronologies, allegation-vs-response comparisons, and citation-backed draft briefings |

### How to Implement RAG Cleanly in TerraCase

1. **Vector Storage (`pgvector` in PostgreSQL 16):**
   - Enable the `pgvector` extension in Postgres (`CREATE EXTENSION IF NOT EXISTS vector;`) via an Alembic migration.
   - Add a `document_chunks` table (`id`, `corpus_type`, `complaint_id`, `case_id`, `document_id`, `page_number`, `chunk_index`, `content`, `embedding vector(...)`, `metadata jsonb`).
   - Using `pgvector` inside the existing Postgres database lets you filter every similarity search with `WHERE case_id = :case_id` in SQL—preventing cross-case data leakage by design.

2. **Ingestion Pipeline (in the Redis Worker):**
   - Triggered automatically when a document is uploaded and passes malware scanning:
     1. Extract text (`text/plain` directly, PDF via `pymupdf`, scanned PDFs/images via `pytesseract`).
     2. Split into overlapping chunks (~500–800 tokens) preserving `page_number` and character offsets.
     3. Generate embeddings and store in `document_chunks`.

3. **Retrieval & Grounded Generation:**
   - **Authorize first:** Verify the caller has record-level access to `complaint_id` / `case_id`.
   - **Retrieve with hard filters:** Query `document_chunks` filtered by `case_id` / `complaint_id` (and optionally `corpus_type = 'institutional'`).
   - **Require citations:** Prompt the model to return structured JSON linking every finding or summary point to `[document_id, page_number, exact_quote]`.

4. **Privacy, Legal & Safety Guardrails:**
   - **Data Protection (Kenya DPA, 2019):** Keep `AI_EXTERNAL_PROCESSING_APPROVED=false` by default; redact sensitive PII before calling external APIs, or use self-hosted/VPC embedding and LLM endpoints for case evidence.
   - **Human-in-the-loop:** Clearly label all RAG outputs as *unverified AI-assisted drafts* and never allow automated decisions on complaint eligibility, disciplinary findings, or financial obligations.

---

## 5. AI Voice Calling Agent — Technical Engineering Plan

### 5.1 Effectiveness & Scoped Use Cases
A voice calling agent is highly effective in TerraCase for **accessibility and outreach** (especially English/Swahili callers who miss emails or prefer phone interaction), provided it is strictly limited to non-decisional workflows:

1. **Outbound Clarification & Deadline Reminders:** Automatically call complainants when Registry creates a `complaint_information_request` (`awaiting_information`) or when an ADR session is scheduled.
2. **Inbound Status Lookup:** Allow callers to check their complaint/case status using their complaint/case reference plus phone/OTP verification.
3. **Assisted Intake (Huduma-style):** Collect structured intake fields over the phone and save a **draft** complaint in TerraCase for human officer verification.
4. **ADR Attendance Confirmation:** Confirm party availability and record attendance responses ahead of mediation sessions.

**Strict Boundaries:** The voice agent must never provide legal advice, make eligibility/disciplinary decisions, or disclose sensitive evidence/internal notes.

---

### 5.2 Streaming Voice Pipeline Architecture

To feel natural (target < 800ms end-to-end turn latency), the voice agent must use a **full-duplex streaming pipeline** rather than turn-by-turn file uploads:

```text
Caller (PSTN / Mobile)
   │
   ▼
Telephony Gateway (Africa's Talking SIP / Twilio Media Streams) ──OR── Browser WebRTC (LiveKit)
   │  (Bidirectional PCM/Opus audio over WebSocket or WebRTC)
   ▼
Voice Orchestrator Service (Python: Pipecat or LiveKit Agents)
   ├── 1. VAD (Silero VAD) ───────────────► Detects speech start/end & caller barge-in (interrupts TTS)
   ├── 2. STT (Faster-Whisper / Groq / Deepgram) ► Streams transcript chunks
   ├── 3. LLM + Tool Router (Llama 3 / Gemini)   ► Calls scoped TerraCase FastAPI endpoints
   └── 4. TTS (Kokoro-82M / Cartesia / Edge-TTS) ► Streams synthesized audio frames back to caller
```

---

### 5.3 Cost-Optimized Model & Voice Stack

| Layer | Option A: \$0 AI Stack (Self-Hosted) | Option B: Ultra-Cheap / Free-Tier Cloud | Engineering Notes |
|---|---|---|---|
| **Orchestrator** | **Pipecat** or **LiveKit Agents** (Python) | Same (self-hosted container) | Handles WebSocket/WebRTC audio framing, VAD, and barge-in cancellation. |
| **VAD** | **Silero VAD** | **Silero VAD** | Runs on CPU (< 5ms/frame); essential for natural interruption handling. |
| **STT** | **Faster-Whisper** (`whisper-large-v3-turbo` or `small`) | **Groq Whisper** (free tier) or **Deepgram** (\$200 credit) | Supports English & Swahili; stream audio in 20–30ms frames. |
| **LLM** | **Llama 3.1 / Qwen 2.5** via **Ollama / vLLM** | **Groq** (free tier) or **Gemini Flash** (free tier) | Use constrained JSON/function-calling schemas for tool invocations. |
| **TTS (Human-like)** | **Kokoro-82M** (Apache-2.0, CPU/small GPU) or **Chatterbox / XTTS-v2** | **`edge-tts`** (free prototyping) / **Cartesia Sonic** / **OpenAI `gpt-4o-mini-tts`** | Stream sentence-by-sentence from LLM output to TTS so first audio plays immediately. |
| **Telephony** | **LiveKit WebRTC** (\$0 for in-app calls) | **Africa's Talking** (Kenya PSTN/SIP) or **Twilio** | PSTN minutes incur telco charges; keep calls concise (1–3 min). |

---

### 5.4 Integration with TerraCase Backend (`apps/api` & Redis Worker)

1. **Outbound Call Triggering (Redis Worker):**
   - When Registry submits an information request or ADR schedules a session, enqueue a `voice_reminder` job in `background_jobs` (with `retry_at` and `max_attempts`).
   - The Redis worker checks user communication preferences and business-hour windows (EAT / `Africa/Nairobi`), then triggers the telephony gateway to dial out and connect the call to the Voice Orchestrator.

2. **Dedicated Scoped Internal API Endpoints (`/api/v1/voice/...`):**
   - Authenticate the Voice Orchestrator to FastAPI using a dedicated service credential / internal JWT (never expose raw DB access to the LLM).
   - **Caller Verification:** Before reading any record, require `complaint_reference` + 6-digit OTP sent via SMS (or verified caller ID + PIN), returning only public-safe status summaries.
   - **Draft / Note Creation:** Write caller responses to `complaint_responses` or `complaint_notes` tagged `source="voice_agent"` and `verified=False`.

3. **Data Model & Audit Additions:**
   - Add a `voice_call_logs` table (`id`, `complaint_id`, `case_id`, `direction`, `caller_phone_hash`, `consent_recorded`, `duration_seconds`, `transcript`, `outcome`, `created_at`).
   - Record `voice_call_started` and `voice_call_completed` in `AuditLog`.

---

### 5.5 Latency, Security & Compliance Guardrails

- **Latency optimization:** Stream LLM tokens directly into sentence buffers for TTS; keep system prompts short; pre-warm VAD/TTS models in memory at container startup.
- **Barge-in handling:** When Silero VAD detects user speech while TTS is playing, immediately flush the outbound audio buffer and cancel the in-flight TTS stream.
- **Kenya Data Protection Act (2019) & Consent:**
  - Play an upfront disclosure at call start: *"This is an automated assistant from the Advocates Complaints Commission. This call is recorded for case support."*
  - Require explicit verbal/DTMF confirmation before collecting personal details.
  - Gate any external STT/LLM/TTS cloud calls behind `AI_EXTERNAL_PROCESSING_APPROVED` (prefer self-hosted Faster-Whisper + Kokoro-82M + local/VPC LLM for sensitive evidence).
- **Fallback to Human:** Always support pressing `0` or saying *"agent"* / *"officer"* to transfer or schedule a callback with Huduma/Registry staff.
