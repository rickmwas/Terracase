# TerraCase AI Architecture — Implementation Roadmap

**Status:** Proposed Phased Plan (No Implementation Yet)  
**Dependency Rule:** Security, DB invariants, PostgreSQL test parity, and Redis worker reliability MUST land before RAG ingestion or LiveKit Voice rollout.

---

## 1. Dependency Graph

```text
[Phase 0: DB Invariants, UUID Fixes & Postgres CI]
        |
        +-------------------------------+
        |                               |
        v                               v
[Phase 1: Security Hardening,    [Phase 2: Redis Worker, Outbox
 Magic Bytes, Malware Scan &      Leases & Private Object Storage]
 Audit Completeness]                    |
        |                               |
        +---------------+---------------+
                        |
                        v
        [Phase 3: AI Control Plane &
         Service-to-Service Auth]
                        |
          +-------------+-------------+
          |                           |
          v                           v
[Phase 4: pgvector + FTS       [Phase 5: LiveKit Voice PoC,
 Two-Corpus Hybrid RAG]         SIP Adapter & Call State Machine]
          |                           |
          +-------------+-------------+
                        |
                        v
        [Phase 6: Multilingual Eval,
         Frontend AI/Voice UI & Prod Hardening]
```

---

## 2. Phase-by-Phase Execution Plan

### Phase 0 — PostgreSQL Parity, Invariants & Critical Bug Fixes (Blocker)
- **Changes:**
  - Fix `case_id: str` / `briefing_id: str` -> `UUID` in [investigations.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/api/routes/investigations.py).
  - Lock parent `Case` row in `assign_case` ([cases.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/api/routes/cases.py)) and reconcile `FINANCE_OFFICER` in `require_case_access` ([case_access.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/services/case_access.py)).
  - Fix refund netting in `/api/v1/reports/overview` ([reports.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/api/routes/reports.py)).
  - Migration `0008`: partial unique indexes on `case_assignments` and `settlement_agreements`, `audit_logs` immutability trigger.
  - Update [ci.yml](file:///c:/Users/rickm/Downloads/Terracase/.github/workflows/ci.yml) and [conftest.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/tests/conftest.py) to run `pytest` against PostgreSQL 16.
- **Tests:** Concurrent assignment race test, concurrent settlement consent test, Postgres UUID/enum integration tests.
- **Rollback:** Standard Alembic `downgrade` of `0008`; route fixes are backward-compatible.

### Phase 1 — Security, Upload Validation & Audit Completeness (Blocker)
- **Changes:**
  - Replace in-memory `AuthenticationRateLimiter` ([rate_limit.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/core/rate_limit.py)) with Redis-backed limiter.
  - Wire `forgot_password` ([auth.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/api/routes/auth.py)) to enqueue email reset delivery via `BackgroundJob` + `SMTPEmailProvider`.
  - Add Origin/Referer check on `/auth/refresh` and `/auth/logout`; add `HTTPBearer` to FastAPI OpenAPI.
  - Validate file magic bytes on upload (`complaints.py`) and integrate ClamAV (or equivalent) malware scanning before setting `malware_scan_status = "clean"`.
  - Populate `previous_values`/`new_values`/`metadata_json` in `record_audit` and audit all document/text/audio downloads.
- **Rollback:** Feature-flag Redis rate limiter fallback; ClamAV scan can be swapped via `MALWARE_SCAN_PROVIDER`.

### Phase 2 — Redis Worker, Outbox Leases & Private Object Storage
- **Changes:**
  - Add `redis` / `arq` to `apps/api/requirements.txt` and `worker` + `web` services to [docker-compose.yml](file:///c:/Users/rickm/Downloads/Terracase/docker-compose.yml).
  - Add `locked_at`, `locked_by`, `dead_lettered_at`, `payload_json` to `BackgroundJob` so stalled `"processing"` jobs recover automatically.
  - Implement S3-compatible/MinIO adapter in [storage.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/services/storage.py) behind `storage_provider` setting.
  - Replace Windows-only `pyttsx3` (`sapi5`) in [worker.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/worker.py) with a Linux-compatible TTS provider.
- **Rollback:** Keep `LocalDocumentStorage` behind `STORAGE_PROVIDER=local` for dev; DB polling remains fallback if Redis queue is disabled.

### Phase 3 — AI Control Plane & Service Identities
- **Changes:**
  - Migration `0010`: `service_principals`, `ai_action_requests`, `ai_tool_executions`.
  - Implement `ai_policy.py` (Tier 1/2/3 enforcement, idempotency, PII redaction) and `/api/v1/ai/...` approval routes.
  - Implement scoped service JWT verification for internal service callers.
- **Tests:** Policy matrix unit tests proving Tier 3 actions are always rejected (`403`) and Tier 2 actions require human approval.

### Phase 4 — Two-Corpus Hybrid RAG (`pgvector` + PostgreSQL FTS)
- **Changes:**
  - Switch Postgres image to `pgvector/pgvector:pg16` in `docker-compose.yml` and `ci.yml`.
  - Migration `0009`: `vector` extension, `institutional_documents`, `institutional_chunks`, `document_chunks` with HNSW + GIN indexes.
  - Upgrade [documents.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/services/documents.py) to return page-by-page text with `page_number`, `char_start`, `char_end`, and `sha256`.
  - Build chunker + embedding worker task + `rag.py` hybrid RRF retrieval + citation-enforced generation + pre-retrieval ACL enforcement.
- **Tests:** Cross-case isolation test (user with access to Case A cannot retrieve chunks from Case B); citation verification test; version superseding test.

### Phase 5 — LiveKit Voice Runtime PoC & Integration
- **Changes:**
  - Create `apps/voice` Python service (`livekit-agents`, Silero VAD, STT, LLM, TTS).
  - Migration `0011`: `voice_call_sessions`, `voice_callback_requests`, `voice_webhook_events`.
  - Add `/api/v1/internal/voice/...` (scoped service JWT) and `/api/v1/webhooks/voice/...` (LiveKit/SIP signature verification) to `apps/api`.
  - Add outbound call controller job in `worker.py` respecting `Africa/Nairobi` business hours and communication preferences.
- **PoC Gate:** Verify SIP trunking (Africa's Talking or Twilio) + LiveKit Room audio + < 800ms turn latency + DTMF/voice transfer before production rollout.

### Phase 6 — Multilingual Evaluation, Frontend UI & Release Readiness
- **Changes:**
  - Run English + Kiswahili + Sheng synthetic eval suite (no live personal case data).
  - Add Next.js UI for AI citation inspection, AI action approval queue, and voice call logs/callbacks.
  - Add Playwright E2E suite covering all 8 roles against PostgreSQL.

---

## 3. Architecture Decisions Requiring Human Input

1. **Telephony / SIP Provider for Kenya PSTN:** Africa's Talking SIP vs. Twilio Elastic SIP Trunking (cost per minute, local caller ID, SIP REFER support for human transfer).
2. **LLM / Embedding / STT / TTS Hosting Boundary (Kenya DPA 2019):** Self-hosted/VPC models (Faster-Whisper + Kokoro-82M + Ollama/vLLM + local embeddings) vs. approved cloud APIs with PII redaction and DPA addenda.
3. **Object Storage Target:** MinIO (self-hosted S3-compatible) vs. AWS S3 / GCS in production.
4. **Finance Officer Authorization Scope:** Should `FINANCE_OFFICER` remain global across all cases or be scoped to assigned/regional cases?
5. **Advocate Document Access:** Should advocates be granted read-only access to specific complainant documents via `AdvocateCaseAccess`, or only formal notices/responses?
