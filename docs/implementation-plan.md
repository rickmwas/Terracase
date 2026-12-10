# TerraCase — Implementation Plan to Production

**Created:** 2026-12-08  
**Status:** Active  
**Scope:** Foundation → RAG → Voice Agent  

This plan converts the current development foundation into a shippable product. It is broken into four tracks executed in order. Each task has a clear owner file, what done looks like, and no ambiguity about what to touch.

---

## How to Read This Plan

Each task lists:
- **What:** what to build or fix
- **Where:** exact files to create or modify
- **Done when:** the verifiable acceptance criterion

A task is complete only when its "done when" check passes. No task depends on a later track.

---

## Track 1 — Security & Auth Hardening
*Gate: nothing ships until this track is green.*

### T1-1 — Redis-backed rate limiter
**What:** Replace the in-memory `AuthenticationRateLimiter` with one backed by Redis so it works across multiple API processes.  
**Where:** `apps/api/app/core/rate_limit.py`  
**Done when:** Two concurrent API processes both respect the same per-IP rate limit counter; existing rate limit tests pass against the new implementation.

### T1-2 — Reject placeholder secrets on startup
**What:** The `validate_production_security` validator in `Settings` already checks `JWT_SECRET_KEY` and `AUTH_COOKIE_SECURE` for `APP_ENV=production`. Verify it also rejects `JWT_SECRET_KEY = "change-this-in-production"` (the value in `docker-compose.yml`) and `"change-me-before-production"` (the default in `config.py`). Update `docker-compose.yml` to use an env-var reference (`${JWT_SECRET_KEY}`) instead of a hardcoded placeholder.  
**Where:** `apps/api/app/core/config.py`, `docker-compose.yml`  
**Done when:** Starting the API with `APP_ENV=production` and either placeholder value raises a `ValueError` at startup; `test_config.py` covers both strings.

### T1-3 — File magic-byte validation
**What:** Before saving any uploaded file, read the first 16 bytes and compare against expected magic bytes for the allowed MIME types (`application/pdf`, `image/png`, `image/jpeg`, `text/plain`). Reject mismatches with `400`.  
**Where:** `apps/api/app/services/storage.py` (add `validate_file_signature(content: bytes, declared_mime: str) -> None`), called from every upload endpoint in `complaints.py`, `cases.py`, `investigations.py`.  
**Done when:** Uploading a `.png` with `content-type: application/pdf` returns `400`; a valid PDF returns `201`.

### T1-4 — Private object storage adapter
**What:** Add an S3-compatible storage adapter alongside `LocalDocumentStorage`. The active adapter is selected by `STORAGE_PROVIDER=local|s3`. Local storage stays for development; production uses S3/MinIO.  
**Where:** `apps/api/app/services/storage.py` (add `S3DocumentStorage` class implementing the same `save`/`read` interface), `apps/api/app/core/config.py` (add `s3_bucket`, `s3_endpoint_url`, `s3_access_key_id`, `s3_secret_access_key` settings).  
**Done when:** `STORAGE_PROVIDER=s3` with valid MinIO credentials saves and retrieves a document via presigned URL; `STORAGE_PROVIDER=local` still works unchanged.

### T1-5 — Malware scanning stub → real integration
**What:** The worker checks `document.malware_scan_status == "clean"` before processing, but nothing ever sets it to `"clean"` in production. Add a `ClamAV`-backed scanner (via `clamd` socket or `pyclamd`) selectable by `MALWARE_SCANNER=none|clamav`. When `none`, auto-mark documents clean (dev only). When `clamav`, scan before marking.  
**Where:** `apps/api/app/services/documents.py` (add `scan_document(content: bytes) -> Literal["clean", "infected"]`), `apps/api/app/core/config.py` (add `malware_scanner`, `clamav_socket` settings), called from upload endpoints before persisting.  
**Done when:** With `MALWARE_SCANNER=clamav` a file containing the EICAR test string is rejected with `422` and `malware_scan_status = "infected"`; a clean file is accepted.

### T1-6 — Password reset email delivery
**What:** `forgot_password` creates a `PasswordResetToken` but never sends the email. Wire it to `get_email_provider().send()`. Use a simple text template: `"Reset your TerraCase password: {reset_url}"`. Log a warning if `EMAIL_PROVIDER` is not configured rather than silently dropping the token.  
**Where:** `apps/api/app/api/routes/auth.py` (`forgot_password` handler), `apps/api/app/services/email.py` (no changes needed, already has SMTP provider).  
**Done when:** With `EMAIL_PROVIDER=smtp` configured, calling `POST /api/v1/auth/password/forgot` with a valid email triggers an SMTP send; with no provider configured, a `WARNING` log line is emitted and the response still returns `202`.

### T1-7 — CSRF / origin validation for cookie endpoints
**What:** `POST /api/v1/auth/refresh` and `POST /api/v1/auth/logout` are authenticated by HttpOnly cookie and have no CSRF token. Add `Origin`/`Referer` header validation: reject requests whose origin is not in `APP_CORS_ORIGINS`.  
**Where:** `apps/api/app/api/routes/auth.py` (add `verify_same_origin(request: Request)` dependency on `refresh` and `logout`).  
**Done when:** A `POST /api/v1/auth/refresh` with `Origin: https://evil.example.com` returns `403`; from an allowed origin returns normally.

### T1-8 — Record-level auth audit
**What:** Audit the five route modules (`finance.py`, `adr.py`, `advocates.py`, `cases.py`, `complaints.py`) against `require_case_access`. Confirm every mutating endpoint that operates on a specific case or complaint calls it. The `case_access.py` service already exists and covers all roles correctly — this task is about confirming coverage and filling any gaps found.  
**Where:** `apps/api/app/api/routes/finance.py`, `adr.py`, `advocates.py`, `cases.py`, `complaints.py`  
**Done when:** Every `POST`/`PATCH`/`DELETE` endpoint on a specific resource calls `require_case_access` or an equivalent ownership check; a test asserts that a user with the wrong case assignment gets `403`.

---

## Track 2 — Worker & Integrations
*Can start once T1-1 through T1-3 are done.*

### T2-1 — Wire the worker to run continuously
**What:** The worker loop exists in `apps/api/app/worker.py` and processes `background_jobs`. It needs to be runnable as a persistent service. Add a `worker` service to `docker-compose.yml` that runs `python -m app.worker`. Add a `Dockerfile.worker` or reuse the API Dockerfile with a different command.  
**Where:** `docker-compose.yml`, `apps/api/Dockerfile` (or new `apps/api/Dockerfile.worker`)  
**Done when:** `docker compose up worker` starts the worker loop; a manually inserted `background_job` row with `status=queued` gets picked up and processed within 10 seconds.

### T2-2 — PDF and image OCR extraction
**What:** `extract_document_with_provenance` in `documents.py` currently handles only `text/plain`. Add PDF extraction via `pymupdf` (`fitz`) and scanned-image OCR via `pytesseract` (gated behind `OCR_PROVIDER=tesseract`). Keep the existing `text/plain` path unchanged.  
**Where:** `apps/api/app/services/documents.py`  
**Done when:** A PDF upload with extractable text returns `extraction_method = "pdf_text"` and populated `extracted_text`; a scanned PNG with `OCR_PROVIDER=tesseract` returns `extraction_method = "ocr"`.

### T2-3 — TTS audio briefing on non-Windows
**What:** `process_audio_briefing` in `worker.py` raises `RuntimeError` on non-Windows because it uses `pyttsx3` with SAPI5. Add a `TTS_PROVIDER=sapi5|kokoro|edge_tts` switch. `edge_tts` (zero-cost, Python package) works cross-platform and is a suitable production default. `sapi5` stays for Windows dev.  
**Where:** `apps/api/app/worker.py`, `apps/api/app/core/config.py`  
**Done when:** With `TTS_PROVIDER=edge_tts`, a `tts_briefing` job produces a valid `.wav` or `.mp3` file on Linux; existing Windows sapi5 path still works.

### T2-4 — Notification delivery integration
**What:** `Notification` rows with `channel=email` are queued as `email_notification` background jobs and the worker delivers them. Confirm the full path works end-to-end: complaint created → notification row inserted → background job queued → worker picks it up → email sent. Add an `SMS_PROVIDER` stub (Africa's Talking adapter interface, not yet wired) for future.  
**Where:** `apps/api/app/worker.py` (`process_email_notification`), `apps/api/app/services/email.py`  
**Done when:** An `email_notification` background job created manually results in SMTP delivery (verified in test with a mock SMTP server); a `notification` row with `channel=sms` is logged as `"sms provider not configured"` without crashing the worker.

### T2-5 — Add `web` and `worker` to docker-compose
**What:** `docker-compose.yml` has `postgres`, `redis`, and `api`. Add `web` (Next.js, `npm run start`, depends on `api`) and `worker` (Python worker, depends on `postgres` + `redis`). Add healthchecks to `api` and `worker`.  
**Where:** `docker-compose.yml`, `apps/web/Dockerfile` (create if missing)  
**Done when:** `docker compose up` starts all five services and `curl http://localhost:3000` and `curl http://localhost:8000/health` both return `200`.

---

## Track 3 — Missing API Surface & Frontend
*Can start in parallel with Track 2.*

### T3-1 — ADR read/list endpoints
**What:** ADR sessions and agreements have no list endpoints, so the frontend loses history on reload. Add `GET /api/v1/adr/referrals` (list for current user's role), `GET /api/v1/adr/referrals/{id}/sessions` (list sessions), `GET /api/v1/adr/referrals/{id}/agreements` (list agreements).  
**Where:** `apps/api/app/api/routes/adr.py`  
**Done when:** An ADR officer calling `GET /api/v1/adr/referrals` sees only their assigned referrals; admin sees all; `403` for non-ADR roles.

### T3-2 — Complainant portal endpoints
**What:** Complainants need to view their complaint status history, document list, and permitted financial summary (amounts owed, paid) without leaking internal notes or investigator observations. Add `GET /api/v1/complaints/{id}/status-history`, `GET /api/v1/complaints/{id}/documents`, `GET /api/v1/complaints/{id}/financials` (public-safe view).  
**Where:** `apps/api/app/api/routes/complaints.py`  
**Done when:** A complainant user gets their own complaint's history and documents; calling with another user's complaint ID returns `403`.

### T3-3 — Investigator findings and interview records
**What:** Investigators need to record structured findings (conclusion, recommendation, severity) and interview notes linked to a case. Add `POST /api/v1/cases/{id}/investigation/findings`, `GET /api/v1/cases/{id}/investigation/findings`, `POST /api/v1/cases/{id}/investigation/interviews`.  
**Where:** `apps/api/app/api/routes/investigations.py`, `apps/api/app/models/models.py` (add `InvestigationFinding` and `InterviewRecord` models if not present, or use existing `InvestigationNote`)  
**Done when:** An investigator assigned to a case can POST and GET findings; a different investigator gets `403`.

### T3-4 — Fix reports financial aggregation
**What:** `GET /api/v1/reports/overview` groups `FinancialTransaction` by `currency + status` and sums raw amounts. Refunds should be subtracted from payments to give net collected per currency. Fix the aggregation and add `transaction_type` breakdown.  
**Where:** `apps/api/app/api/routes/reports.py`  
**Done when:** A case with a KES 10,000 payment and a KES 2,000 refund shows `net_collected: 8000` in the overview response.

### T3-5 — OpenAPI security scheme
**What:** FastAPI's generated `/docs` has no `BearerAuth` security scheme, so the Swagger UI can't authenticate. Add `HTTPBearer` to the FastAPI app configuration and annotate all protected routers.  
**Where:** `apps/api/app/main.py`  
**Done when:** `GET /openapi.json` contains `"securitySchemes": {"BearerAuth": {"type": "http", "scheme": "bearer"}}` and all protected endpoints list it under `"security"`.

### T3-6 — Frontend: wire missing portal pages
**What:** Several frontend pages exist as shells but hit endpoints that don't exist yet (blocked by T3-1 through T3-3). Once those endpoints exist, wire the pages:
- `apps/web/src/app/adr/referrals/[id]/page.tsx` — load sessions and agreements
- `apps/web/src/app/complainant/complaints/[id]/page.tsx` — load status history and documents
- `apps/web/src/app/investigator/cases/[id]/page.tsx` — load and submit findings  

**Where:** Files listed above, `apps/web/src/lib/api.ts` (add new API calls)  
**Done when:** Each page renders real data from the API without console errors; empty states show a human-readable message rather than a spinner.

---

## Track 4 — Testing & CI/CD
*Can start once Track 1 is complete; run in parallel with Tracks 2–3.*

### T4-1 — Run test suite against PostgreSQL
**What:** `conftest.py` currently uses `sqlite+aiosqlite` for the test DB. Add a Postgres test mode: when `TEST_DATABASE_URL` points to a `postgresql+asyncpg://` DSN, use it. This catches UUID, enum, and `pgvector` issues that only surface on Postgres.  
**Where:** `apps/api/tests/conftest.py`, `apps/api/app/core/config.py`  
**Done when:** `TEST_DATABASE_URL=postgresql+asyncpg://terracase:terracase@localhost:5432/terracase_test pytest -q` passes all 35 tests (or more with new tests) with zero SQLite-specific workarounds.

### T4-2 — GitHub Actions CI pipeline
**What:** Create `.github/workflows/ci.yml` with two jobs: `backend` and `frontend`. Backend: spin up `pgvector/pgvector:pg16` and `redis:7-alpine` service containers, run `alembic upgrade head`, then `pytest -q`. Frontend: `npm ci`, `npm run lint:web`, `npm run typecheck:web`, `npm run test`, `npm run build:web`. Run on every PR and push to `main`.  
**Where:** `.github/workflows/ci.yml` (create)  
**Done when:** A PR with a failing test blocks merge; a PR with all checks passing shows green; `alembic check` is included so a missing migration fails CI.

### T4-3 — Playwright end-to-end tests
**What:** Add a Playwright test suite covering the core lifecycle: register complainant → submit complaint → registry assigns investigator → investigator adds note → ADR referral → settlement agreement → finance records payment. Each step uses a real browser against a local running stack.  
**Where:** `apps/web/e2e/` (create directory), `apps/web/playwright.config.ts` (create)  
**Done when:** `npx playwright test` runs the lifecycle test against a local stack seeded by `seed_demo.py` and all assertions pass; the test is included in CI as an optional (non-blocking) job until stable.

### T4-4 — Branch protection
**What:** Enable GitHub branch protection on `main`: require CI pass (`backend`, `frontend` jobs), require at least one code-owner review, disallow force push.  
**Where:** GitHub repository settings (manual step, documented in `CONTRIBUTING.md`)  
**Done when:** `CONTRIBUTING.md` documents the branch protection rules and a test PR cannot be merged without CI green.

---

## Track 5 — RAG (Retrieval-Augmented Generation)
*Starts after Track 1 is complete and Track 2 worker is running (T2-1, T2-2 done).*

The RAG infrastructure already exists in the codebase (`rag.py`, `pgvector` migration, `DocumentChunk` model, `index_case_document` in the worker). The tasks here complete and harden it.

### T5-1 — Enable pgvector and seed institutional corpus
**What:** Migration `20261208_0009` enables `pgvector`. Confirm it runs cleanly on a fresh DB. Write a seeding script `apps/api/app/scripts/seed_institutional_corpus.py` that loads the Advocates Act (Cap. 16) and ACC procedural rules as `InstitutionalDocument` rows and queues them for indexing.  
**Where:** `apps/api/app/scripts/seed_institutional_corpus.py` (create), `apps/api/migrations/versions/` (verify `0009` runs clean)  
**Done when:** Running the seed script populates `institutional_documents` and the worker indexes them into `institutional_chunks`; `GET /api/v1/cases/{id}/ai/search?q=jurisdiction` returns at least one institutional hit.

### T5-2 — Case evidence ingestion pipeline end-to-end
**What:** Upload → malware scan → worker `document_extract` job → `extract_document_with_provenance` → `index_case_document` → `document_chunks` with embeddings. Verify this full path works for PDF and plain text. The worker already calls `index_case_document`; this task confirms no broken links.  
**Where:** `apps/api/app/worker.py`, `apps/api/app/services/rag.py`  
**Done when:** Upload a PDF to a case, let the worker process it, then call `GET /api/v1/cases/{id}/ai/search?q=<term from PDF>` and get a `case_evidence` chunk back with the correct `case_id` ACL filter applied.

### T5-3 — Hybrid search and citation endpoint
**What:** `rag.py` has `semantic_search`, `lexical_search`, and `hybrid_search`. Wire `hybrid_search` as the default for `GET /api/v1/cases/{id}/ai/search`. Require that every result includes `document_id`, `page_number`, and `content` so the frontend can render source citations.  
**Where:** `apps/api/app/api/routes/case_ai.py`  
**Done when:** A search returns results with `corpus_type`, `document_id`, `page_number`, `content`, and `score`; institutional and case evidence results are both returned when both corpora have matching chunks.

### T5-4 — AI-assisted triage and assessment
**What:** Enable the AI triage path in `case_ai.py`. When `AI_PROVIDER` is set (Gemini, Ollama, or OpenAI), generate a `StructuredAssessment` for a complaint using retrieved RAG context. Gate external calls behind `AI_EXTERNAL_PROCESSING_APPROVED=true`. Label all outputs as unverified drafts in the API response (`"verified": false`).  
**Where:** `apps/api/app/api/routes/case_ai.py`, `apps/api/app/services/case_ai.py`  
**Done when:** `POST /api/v1/cases/{id}/ai/assess` with `AI_PROVIDER=ollama` returns a structured assessment JSON with `jurisdiction_concern`, `clarification_questions`, and `"verified": false`; with `AI_PROVIDER=none` returns `501`.

### T5-5 — RAG access control test coverage
**What:** Add tests proving cross-case data isolation: a user assigned to Case A cannot retrieve chunks from Case B via the search endpoint, even if they know Case B's ID.  
**Where:** `apps/api/tests/test_phase1_rag_postgres.py`  
**Done when:** The cross-case isolation test passes against a Postgres test database.

---

## Track 6 — Voice Agent
*Starts after Track 2 is complete and T5-2 (document pipeline) is working.*

The voice sandbox skeleton exists (`voice.py`, route, migration `0012`). These tasks make it operational on a $0, non-simulated basis.

### Voice Testing Strategy — three tiers (researched 2026-12-10)

**Research findings (sources: AT help center, wapzen.io):**
- **Africa's Talking voice sandbox is not operational.** AT support states it directly: "For Voice, the sandbox is not operational" ([help center](https://help.africastalking.com/en/articles/11532610-voice-sandbox)). SMS/USSD sandbox testing runs in a web [simulator](https://simulator.africastalking.com:1517/), not on handsets. For real voice, AT issues a **live "Test Number"** on the paid live network — outbound calls bill at live rates (~KES 2.40/min Safaricom). So AT cannot provide free, real (non-simulated) voice call testing.
- **Wapzen** ([wapzen.io](https://wapzen.io)) does offer genuinely free real WhatsApp voice calls, and its agent supports **API request tools** that can call TerraCase endpoints during calls. Limitations: WhatsApp-only (no PSTN), configured via dashboard (no code control of VAD/STT/TTS), and the agent runs on **Wapzen's OpenAI GPT backend** — case data leaves our infrastructure, which the `AI_EXTERNAL_PROCESSING_APPROVED=false` gate exists to prevent. Usable for public-safe outreach only.
- **LiveKit WebRTC** gives real, non-simulated voice calls at $0 with full pipeline control. The complainant receives a link (in-app notification / SMS / email) and joins the call from a browser.

**Tier plan:**

| Tier | Mechanism | Cost | Real calls? | Use for |
|---|---|---|---|---|
| 1 | LiveKit WebRTC (browser link) | $0 | Yes | **Primary test-production calling** — full consent + verification control |
| 2 | Wapzen WhatsApp agent | $0 | Yes (WhatsApp) | Optional outreach experiments — public-safe info only, never case evidence |
| 3 | Africa's Talking live Test Number + LiveKit SIP | ~KES 2.40/min | Yes (PSTN) | Production phone calls when budget allows — same LiveKit agent, swap the last mile |

### $0 AI Model Stack for Voice

| Layer | Choice | Why free / how |
|---|---|---|
| **Orchestrator** | LiveKit Agents (Python, Apache 2.0) | Self-hosted, $0 |
| **VAD** | Silero VAD (MIT) | CPU, ~5ms/frame, bundled in `livekit-agents` |
| **STT** | Groq Whisper (`whisper-large-v3-turbo`) | Free tier: no credit card, 7,200 audio-seconds/day ([console.groq.com](https://console.groq.com)) |
| **LLM** | Groq `llama-3.1-8b-instant` | Free tier: 14,400 req/day, 500K tokens/day — fast enough for voice latency |
| **LLM fallback** | Ollama `llama3.1` self-hosted | Zero cost, runs on CPU (slow) or GPU; use when Groq free quota is exhausted |
| **TTS** | Kokoro-82M (Apache 2.0) | 82M params, 327MB weights, runs on CPU, streams sentence-by-sentence |
| **TTS fallback** | `edge-tts` (MIT) | Zero cost, Microsoft Edge cloud TTS over HTTP — no API key needed |

Groq free tier handles about 2 hours of voice per day before hitting the daily cap — enough for test production. Beyond that, Groq paid is $0.05/1M tokens, or swap in self-hosted Ollama.

---

### T6-1 — Self-hosted LiveKit server (WebRTC-first, no SIP yet)
**What:** Add a `livekit` service to `docker-compose.yml` using the official `livekit/livekit-server` image with a generated API key/secret. The SIP server is deferred to Tier 3. Add a `POST /api/v1/voice/rooms` endpoint that mints a LiveKit room token scoped to the complainant's voice session, so the browser link authenticates the caller.  
**Where:** `docker-compose.yml`, `apps/voice-agent/livekit.yaml` (create), `apps/api/app/api/routes/voice.py` (room token endpoint), `apps/api/app/core/config.py` (add `livekit_url`, `livekit_api_key`, `livekit_api_secret`)  
**Done when:** `docker compose up livekit` starts; a browser joins a room with a minted token; the room appears via the LiveKit room list API.

### T6-2 — LiveKit Agents voice pipeline
**What:** Build `apps/voice-agent/` using `livekit-agents`. Pipeline: Silero VAD (bundled) → Groq Whisper STT → Groq `llama-3.1-8b-instant` LLM with TerraCase tool definitions → Kokoro-82M TTS (with `edge-tts` fallback). The LLM calls scoped `/api/v1/voice/...` FastAPI endpoints via a service JWT. Browser WebRTC callers exercise the full pipeline — real audio, no simulation.  
**Where:** `apps/voice-agent/` (create: `agent.py`, `tools.py`, `tts.py`, `Dockerfile`, `requirements.txt`), `docker-compose.yml`  
**Done when:** A browser test call completes: speech in → Groq transcript → LLM tool call to `/api/v1/voice/status` → TTS audio out; first audio frame under 1500ms on local hardware.

### T6-3 — Call-link delivery from worker
**What:** When the registry creates a `complaint_information_request` or ADR schedules a session, the worker enqueues a `voice_reminder` job. The job sends the complainant a **call link** (in-app notification; SMS/email when configured) that opens the browser voice room — instead of dialling PSTN.  
**Where:** `apps/api/app/worker.py` (new `voice_reminder` job type), `apps/api/app/api/routes/registry.py`, `apps/api/app/api/routes/adr.py`  
**Done when:** Scheduling an ADR session creates the job; the complainant receives a notification containing a working room link; joining connects to the voice agent.

### T6-4 — Kenya DPA consent flow
**What:** Every voice session must play a consent disclosure before collecting data. The agent plays the disclosure and requires a verbal "yes"/"no" (speech-verified — WebRTC callers are in a browser, DTMF not assumed). Decline → `outcome = "consent_declined"`, session ends, no data collected. `consent_recorded = true` only after acceptance. Case evidence is never sent to Groq (external) — only public-safe status fields, unless `AI_EXTERNAL_PROCESSING_APPROVED=true` is explicitly set with PII redaction.  
**Where:** `apps/voice-agent/agent.py`, `apps/api/app/services/voice.py`  
**Done when:** A test call answering "no" logs `consent_declined` and stores no transcript; "yes" proceeds to status lookup; external AI calls respect the approval gate.

### T6-5 — Voice call audit trail
**What:** Confirm `VoiceCallSession` captures `caller_phone_hash` (SHA-256, never raw number), `duration_seconds`, `transcript`, and `outcome`. Write `voice_call_started` and `voice_call_completed` to `AuditLog`.  
**Where:** `apps/api/app/models/models.py`, `apps/api/app/services/voice.py`  
**Done when:** After a completed browser call, `AuditLog` has both rows; `VoiceCallSession` has non-null hash and duration; raw phone numbers never stored.

### T6-6 — (Optional) Wapzen WhatsApp outreach experiment
**What:** Stand up a Wapzen agent on a dedicated WhatsApp number for reminder-style outreach only. Configure an API request tool against a purpose-built public-safe endpoint (`GET /api/v1/voice/public-status?reference=...&otp=...`) returning nothing beyond status. Never point it at case evidence. Document the DPA assessment.  
**Where:** Wapzen dashboard (manual), `apps/api/app/api/routes/voice.py` (public-safe endpoint)  
**Done when:** The Wapzen agent answers complaint-status queries via the public-safe endpoint with no access to confidential fields.

### T6-7 — (Later, paid) PSTN via Africa's Talking
**What:** When budget allows: request an AT live Test Number, add the `livekit/sip` service, and bridge the same LiveKit agent to the phone network. Implement `AfricasTalkingVoiceProvider` with webhook HMAC verification.  
**Where:** `docker-compose.yml`, `apps/api/app/services/voice.py`  
**Done when:** A real Kenyan phone number receives an outbound call routed into the same agent pipeline.

---

## Sequence Summary

```
Track 1 (Security)     ████████████████
Track 2 (Worker)                   ████████████
Track 3 (API surface)          ████████████████
Track 4 (Testing/CI)       ████████████████████████
Track 5 (RAG)                              ████████████
Track 6 (Voice)                                    ████████
```

- **Track 1** is a hard prerequisite for everything else.
- **Tracks 2 and 3** can run in parallel once Track 1 is done.
- **Track 4** testing can start alongside Track 1 completion and runs continuously.
- **Track 5** needs Track 1 (auth) + T2-1 (worker running) + T2-2 (PDF extraction).
- **Track 6** needs Track 2 fully done and T5-2 (evidence pipeline).

---

## Open Decisions

| # | Decision | Chosen / Recommended | Notes |
|---|---|---|---|
| OD-1 | S3-compatible storage provider | MinIO (self-hosted Docker) | Keeps data on-prem; Kenya DPA compliant; $0 |
| OD-2 | AI embedding provider | FastEmbed `paraphrase-multilingual-MiniLM-L12-v2` | Already the configured default; fully local, $0 |
| OD-3 | LLM for RAG/triage | Groq `llama-3.1-8b-instant` free tier → Ollama fallback | Groq free: 14,400 req/day, no card; Ollama is $0 self-hosted |
| OD-4 | Voice STT | Groq Whisper free tier | 7,200 audio-seconds/day free; no card needed at [console.groq.com](https://console.groq.com) |
| OD-5 | Voice TTS | Kokoro-82M (Apache 2.0, CPU, 327MB) | Streams sentence-by-sentence; `edge-tts` as zero-config fallback |
| OD-6 | Voice orchestrator | LiveKit self-hosted (Apache 2.0) + LiveKit Agents SDK | $0; self-hostable; handles WebRTC + SIP on same code path |
| OD-7 | PSTN telephony | LiveKit WebRTC (Tier 1, $0) → AT live Test Number (Tier 3, paid) | AT voice sandbox is **not operational** (confirmed); WebRTC is free and real for test-prod |
| OD-8 | Wapzen | ⚠️ Public-safe outreach only | Useful for free WhatsApp reminders via API tools; runs on Wapzen's GPT — never send case evidence |
| OD-9 | SMS notifications | Africa's Talking SMS | Same account as voice; Kenya rates; sandbox free |
| OD-10 | Payments | M-Pesa Daraja / Flutterwave | Not yet scoped; Track 7 |

---

## Task Checklist (track your progress here)

### Track 1 — Security & Auth
- [x] T1-1 Redis-backed rate limiter
- [x] T1-2 Reject placeholder secrets on startup
- [x] T1-3 File magic-byte validation
- [x] T1-4 Private object storage adapter
- [x] T1-5 Malware scanning integration
- [x] T1-6 Password reset email delivery
- [x] T1-7 CSRF / origin validation for cookie endpoints
- [x] T1-8 Record-level auth audit

### Track 2 — Worker & Integrations
- [x] T2-1 Worker runs as a persistent service
- [x] T2-2 PDF and image OCR extraction
- [x] T2-3 TTS audio briefing cross-platform
- [x] T2-4 Notification delivery end-to-end
- [x] T2-5 Add web and worker to docker-compose

### Track 3 — Missing API Surface & Frontend
- [x] T3-1 ADR read/list endpoints
- [x] T3-2 Complainant portal endpoints
- [x] T3-3 Investigator findings and interview records
- [x] T3-4 Fix reports financial aggregation
- [x] T3-5 OpenAPI security scheme
- [x] T3-6 Frontend: wire missing portal pages

### Track 4 — Testing & CI/CD
- [x] T4-1 Run test suite against PostgreSQL
- [x] T4-2 GitHub Actions CI pipeline
- [x] T4-3 Playwright end-to-end tests
- [ ] T4-4 Branch protection (manual GitHub step)

### Track 5 — RAG
- [ ] T5-1 Enable pgvector and seed institutional corpus
- [ ] T5-2 Case evidence ingestion pipeline end-to-end
- [ ] T5-3 Hybrid search and citation endpoint
- [ ] T5-4 AI-assisted triage and assessment
- [ ] T5-5 RAG access control test coverage

### Track 6 — Voice Agent
- [ ] T6-1 Self-hosted LiveKit server + SIP service
- [ ] T6-2 Africa's Talking SIP trunk adapter
- [ ] T6-3 LiveKit Agents voice pipeline
- [ ] T6-4 Outbound call triggering from worker
- [ ] T6-5 Kenya DPA consent flow
- [ ] T6-6 Voice call audit trail
