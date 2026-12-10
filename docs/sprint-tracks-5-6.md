# TerraCase — Sprint Plan: Tracks 5 & 6 (RAG + Voice) to Completion

**Goal:** Ship the remaining two tracks — RAG retrieval and the $0 real-calling voice agent — leaving TerraCase feature-complete for test production.

**Prerequisites (environment, one-time):**
- Docker Desktop running
- `docker compose up -d postgres redis` then `alembic upgrade head` (applies `0014_findings`)
- A Groq API key (free, no card) from [console.groq.com](https://console.groq.com)

**State of the code today:**
- `rag.py` implements semantic, lexical, hybrid search + `resolve_permitted_scopes` ACLs — **but no HTTP route exposes any of it**
- `index_case_document` runs in the worker (verified in T2-2) with FastEmbed local embeddings (384-dim)
- `voice.py` service + route exist but are **sandbox-locked**: synthetic `ACC-TEST-` references only, Wapzen disabled, Mock provider for tests
- LiveKit: nothing exists yet
- Frontend: no voice call page, no AI search UI

---

## Wave R — RAG (6 tasks, ~60% backend wiring, 40% new code)

### R1 — Environment bring-up + migration verification
**What:** Start Postgres/Redis, apply `0014`, verify `pgvector` extension active, confirm the `document_chunks`/`institutional_chunks` tables carry 384-dim vector columns.  
**Where:** terminal only — `docker compose up -d postgres`, `alembic upgrade head`, then a one-off psql check: `SELECT extname FROM pg_extension;`  
**Done when:** `alembic current` shows `20261209_0014_findings`; `pg_extension` lists `vector`.

### R2 — RAG search endpoint (the big wiring gap)
**What:** `rag.py`'s `hybrid_search` + `resolve_permitted_scopes` are fully built but unreachable. Add `GET /api/v1/cases/{case_id}/ai/search?q=...` to `case_ai.py`: load case → `require_case_access` → `resolve_permitted_scopes(db, user, requested_case_id=case.id)` → `hybrid_search(...)` → return chunks with citation fields (`document_id`, `page_number`, `paragraph_index`, `content`, `score`, `corpus_type`, `citation_code`). Response labelled `verified: false` (AI-assisted, not a finding).  
**Where:** `apps/api/app/api/routes/case_ai.py`, `apps/api/app/schemas/case_ai.py` (response model)  
**Done when:** An investigator assigned to Case A searching a term present in an indexed document gets `case_evidence` chunks; the same user searching against Case B's ID gets 403 (scoped); institutional chunks return when the corpus is seeded (R3).

### R3 — Institutional corpus seed + ingest
**What:** Create `apps/api/app/scripts/seed_institutional_corpus.py`. Loads plain-text legal references (Advocates Act Cap. 16 sections, ACC procedural rules, fee schedule summaries — start with 10–20 curated excerpts, each an `InstitutionalDocument` with `citation_code` like `ADVACT-S.60`) and queues a new `institutional_ingest` background job per document. Add the `institutional_ingest` job type to `worker.py`: reads the doc text → `chunk_extracted_document` → `index_institutional_document` (already implemented).  
**Where:** `apps/api/app/scripts/seed_institutional_corpus.py` (new), `apps/api/app/worker.py`, `docs/legal-corpus/*.txt` (curated source texts)  
**Done when:** Running the script + letting the worker drain results in `institutional_chunks` rows with 384-dim embeddings; `GET .../ai/search?q=costs taxation` returns an institutional hit with the right citation code.

### R4 — Evidence ingestion end-to-end (Postgres, real embeddings)
**What:** Verify the full chain on Postgres: upload PDF → malware clean (scanner=none dev default) → worker `document_extract` → `index_case_document` with real FastEmbed vectors → `retrieval_status = "indexed"`. Fix anything that breaks under asyncpg/Postgres (transaction scope, vector insert).  
**Where:** `apps/api/app/worker.py`, `apps/api/app/services/rag.py` (as needed)  
**Done when:** A real PDF uploaded to a case becomes searchable through R2's endpoint within a minute of worker processing.

### R5 — AI triage/assessment grounded in RAG
**What:** Extend the complaint assessment path: when `AI_PROVIDER=groq` (new adapter) and `AI_EXTERNAL_PROCESSING_APPROVED=true`, build the assessment prompt from retrieved institutional chunks + case evidence, require structured JSON, store provider+prompt hash. Output always carries `"verified": false`. Keep the existing local heuristic path as default fallback.  
**Where:** `apps/api/app/services/ai.py` (add `GroqAssessmentProvider`), `apps/api/app/api/routes/complaints.py` (`assess_complaint` uses retrieved context), `apps/api/app/core/config.py` (`groq_api_key` setting exists as `ai_api_key`; wire provider name)  
**Done when:** `POST /api/v1/complaints/{id}/assess` with Groq configured returns a structured assessment citing at least one institutional chunk; with `AI_PROVIDER=none` the existing heuristic path still passes all tests.

### R6 — Cross-case isolation + Postgres test coverage
**What:** Extend `test_phase1_rag_postgres.py`: user with Case A scope cannot retrieve Case B chunks even when B's ID is passed explicitly; complainant scope excludes institutional corpus; advocate scope follows `AdvocateCaseAccess`.  
**Where:** `apps/api/tests/test_phase1_rag_postgres.py`  
**Done when:** `pytest -m postgres` passes including new isolation tests; run locally against the Docker Postgres.

---

## Wave V — Voice Agent (9 tasks)

### V1 — Un-sandbox the voice service for real references
**What:** The orchestrator hard-rejects anything not `ACC-TEST-*` (`check_call_eligibility`). Add a config-gated real mode: `VOICE_REAL_MODE=false` (default). When true, eligibility accepts real complaint references, resolves `case_status` and `communication_preference` from the DB instead of trusting the payload, and keeps consent + business-hours checks. Synthetic mode stays for CI.  
**Where:** `apps/api/app/services/voice.py` (`check_call_eligibility`, `VoiceOrchestrator.schedule_call`), `apps/api/app/core/config.py` (`voice_real_mode`)  
**Done when:** With `VOICE_REAL_MODE=true`, scheduling a call for a real complaint reference passes eligibility; synthetic tests still pass unchanged.

### V2 — LiveKit server in Docker + config
**What:** Add `livekit` service to `docker-compose.yml` (image `livekit/livekit-server:latest`, host networking or port 7880 + TURN). Generate API key/secret once (`livekit-server generate-config`), store in `.env`. Create `apps/voice-agent/livekit.yaml`.  
**Where:** `docker-compose.yml`, `apps/voice-agent/livekit.yaml`, `.env`  
**Done when:** `docker compose up livekit` runs; a room created via the LiveKit API is visible in `room list`.

### V3 — Room-token endpoint + call-link page
**What:** `POST /api/v1/voice/rooms` — complainant-authenticated, resolves their complaint's active voice session, mints a LiveKit token (identity = complainant id, room = session room, metadata = session id) using `livekit-api` Python package. Returns `{url, token, room}`. Frontend: `/voice/[sessionId]/page.tsx` — a "Join voice call" page using `@livekit/components-react` `LiveKitRoom` + `useVoiceAssistant`-style client, with a pre-join consent notice.  
**Where:** `apps/api/app/api/routes/voice.py`, `apps/api/app/core/config.py` (`livekit_url`, `livekit_api_key`, `livekit_api_secret`), `apps/api/requirements.txt` (`livekit-api`), `apps/web/src/app/voice/[sessionId]/page.tsx` (new), `apps/web/package.json` (`@livekit/components-react`, `livekit-client`)  
**Done when:** A logged-in complainant with an active voice session gets a token and the web page connects to the LiveKit room (audio device prompt appears).

### V4 — Voice-agent service (the pipeline)
**What:** Create `apps/voice-agent/`: a `livekit-agents` worker that joins rooms on demand (agent dispatch by room name). Pipeline: Silero VAD → Groq Whisper STT (`whisper-large-v3-turbo`) → Groq `llama-3.1-8b-instant` LLM (function-calling: `get_status`, `record_response`, `request_callback`, `end_call`) → Kokoro-82M TTS with `edge-tts` fallback. System prompt enforces: disclosure intro, no legal advice, status-only until verified. Service JWT minted for TerraCase API calls. Dockerize, add `voice-agent` to docker-compose.  
**Where:** `apps/voice-agent/` (new: `agent.py`, `tools.py`, `tts.py`, `stt.py`, `Dockerfile`, `requirements.txt`), `docker-compose.yml`  
**Done when:** A browser call (V3 page) round-trips: speak "what is my complaint status" → agent calls TerraCase tool → spoken answer; first audio frame < 1500 ms locally.

### V5 — Service-to-service auth for voice tools
**What:** The agent authenticates to FastAPI with a dedicated service JWT: new `service` role account (or a `ServicePrincipal` row), token minted from a `VOICE_SERVICE_SECRET` (not the user JWT secret), narrow scopes (`voice.tools` only). Tool endpoints accept either a complainant JWT or a service JWT + session reference.  
**Where:** `apps/api/app/core/security.py` (service token create/verify), `apps/api/app/api/routes/voice.py` (service auth dependency + tool endpoints for real sessions), `apps/voice-agent/tools.py`  
**Done when:** Agent tool calls succeed with the service JWT; a stolen service JWT cannot call non-voice endpoints.

### V6 — Consent + verification flow (real mode)
**What:** Agent opens every session with the DPA disclosure and requires a verbal "yes" (speech-verified) before any data step. "No" → session ends, `outcome = "consent_declined"`, nothing stored. Before reading status, the caller must verify: reference + OTP sent via the notification system (email/in-app now; SMS when configured). Map WebRTC sessions onto `VoiceCallSession` rows (room id ↔ session id).  
**Where:** `apps/voice-agent/agent.py`, `apps/api/app/services/voice.py`  
**Done when:** Declined consent test logs the outcome with no transcript; unverified caller cannot retrieve status; verified caller can.

### V7 — Worker `voice_reminder` job → link delivery
**What:** Registry information request / ADR session scheduling enqueues a `voice_reminder` job. Worker: check `communication_preference` and business hours, create the `VoiceCallJob` + session room, send the complainant an in-app notification (+ email if configured) containing the web call-link URL (`{web_base}/voice/{session_id}`).  
**Where:** `apps/api/app/worker.py`, `apps/api/app/api/routes/registry.py`, `apps/api/app/api/routes/adr.py`, `apps/api/app/api/routes/voice.py` (session/room creation helper)  
**Done when:** Requesting information on a complaint produces a notification whose link opens the join page and connects to the agent.

### V8 — Audit trail completion
**What:** Write `voice_call_started`/`voice_call_completed` AuditLog rows on session lifecycle; persist `caller_phone_hash` (when a phone is involved), `duration_seconds`, `transcript`, `outcome` on `VoiceCallSession`; record tool invocations.  
**Where:** `apps/api/app/models/models.py` (verify fields), `apps/api/app/services/voice.py`  
**Done when:** After a completed browser call, both audit rows exist and the session row is fully populated; raw numbers never stored.

### V9 — (Optional) Wapzen public-status endpoint
**What:** `GET /api/v1/voice/public-status?reference=...&otp=...` — rate-limited, returns only `{reference, status}` after OTP verification, no auth cookie needed. For the optional Wapzen API-tool experiment.  
**Where:** `apps/api/app/api/routes/voice.py`  
**Done when:** Endpoint returns status with valid OTP; 429 after abuse; leaks no other field.

---

## Wave F — Frontend + E2E (3 tasks)

### F1 — AI search UI (investigator/ADR portals)
**What:** "Ask the case file" panel on the investigator and ADR case detail pages: search box → `GET /ai/search` → cited chunk list (document name, page, score) with `verified: false` labelling.  
**Where:** `apps/web/src/components/workspace/casework-pages.tsx`, `apps/web/src/lib/api.ts`  
**Done when:** Searching returns cited chunks in the UI; empty state renders when nothing indexed.

### F2 — Voice E2E (Playwright + manual)
**What:** E2E: complainant login → open voice link → consent decline path (agent ends call). Full conversation flow tested manually (mic in CI is not viable) with a documented script.  
**Where:** `apps/web/e2e/voice.spec.ts`  
**Done when:** Decline-path E2E passes; manual script documented in `docs/voice-testing.md`.

### F3 — Seed demo accounts for voice testing
**What:** Extend `seed_demo.py` with a registry officer, ADR officer, and a demo complainant whose `communication_preference = "voice"`.  
**Where:** `apps/api/app/scripts/seed_demo.py`  
**Done when:** Seeded users can log in and trigger V7's link flow.

---

## Dependency Map

```
R1 (env)  ──► R2 (search endpoint) ──► R6 (isolation tests)
R1        ──► R3 (corpus seed)   ──► R2 verification
R1        ──► R4 (evidence E2E)  ──► R5 (grounded triage)

V1 (un-sandbox) ──► V7 (reminder jobs)
V2 (LiveKit)    ──► V3 (tokens + page) ──► V4 (agent) ──► V6 (consent)
V1              ──► V5 (service auth) ──► V4
V4              ──► V8 (audit)
V2              ──► V9 (optional Wapzen)
V4 + V7         ──► F2 (voice E2E)
R2              ──► F1 (search UI)
F3              ──► V7
```

Suggested order: **R1 → R2 → R3 → R4** (RAG usable), then **V1 → V2 → V3 → V5 → V4 → V6 → V7 → V8** (voice complete), with **R5, R6, V9, F1–F3** filling gaps in between.

---

## Checklist

### Wave R — RAG
- [x] R1 Environment + migration 0014 applied (ports moved to 5433/6380 — host 5432 was occupied by another project)
- [x] R2 RAG search endpoint wired (hybrid + ACL) — verified live: 5 institutional hits for "client money", 403 for out-of-scope investigator
- [x] R3 Institutional corpus seeded + ingested (2 docs, 8 chunks, all vectorised)
- [x] R4 Evidence ingestion E2E on Postgres — uploaded evidence doc is top-ranked case_evidence hit
- [x] R5 Groq-grounded triage/assessment — GroqAssessmentProvider + GroqLLMProvider, grounded prompt, 12/12 unit tests pass
- [x] R6 Cross-case isolation tests (Postgres-marked) — 7/7 endpoint isolation tests pass; also fixed a real gap: complainants were blocked from their own case's search endpoint

### Wave V — Voice
- [ ] V1 Un-sandbox voice service (VOICE_REAL_MODE)
- [ ] V2 LiveKit server in docker-compose
- [ ] V3 Room-token endpoint + /voice/[sessionId] join page
- [ ] V4 voice-agent pipeline (VAD→Groq→Kokoro)
- [ ] V5 Service-to-service auth for tools
- [ ] V6 Consent + OTP verification flow
- [ ] V7 Worker voice_reminder → call-link notification
- [ ] V8 Audit trail (audit rows, hashes, duration, transcript)
- [ ] V9 (optional) Wapzen public-status endpoint

### Wave F — Frontend & E2E
- [ ] F1 AI search UI in investigator/ADR portals
- [ ] F2 Voice decline-path E2E + manual test script
- [ ] F3 Demo seed accounts for voice testing
