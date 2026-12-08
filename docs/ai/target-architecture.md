# TerraCase AI Architecture — Target Architecture

**Status:** Proposed Target Architecture (Not Yet Implemented)  
**Core Principle:** Preserve FastAPI (`apps/api`) and PostgreSQL 16 as the system of record. Add Redis-backed workers, `pgvector` + FTS hybrid RAG, an AI Control Plane, and a separate LiveKit Voice Runtime without duplicating domain logic or granting LLMs direct DB access.

---

## 1. High-Level System Topology

```text
+--------------------+         +----------------------------------+
|   Next.js 16 Web   |         |   PSTN / SIP (Africa's Talking   |
|    (apps/web)      |         |   or Twilio) / WebRTC Clients    |
+---------+----------+         +----------------+-----------------+
          | HTTPS (JWT + Cookie)                | SIP / RTP / WebRTC
          v                                     v
+---------+----------+         +----------------+-----------------+
|   FastAPI Core     |<--------|   LiveKit Server + SIP Bridge    |
|    (apps/api)      |  Webhooks                +--------+--------+
|                    |<--------+                         | Room Audio
| - Domain Routes    |  Scoped |                         v
| - AI Control Plane |  Svc JWT|        +----------------+--------+
| - Policy & Audit   |         |        |  Voice Runtime Service  |
+----+----+----+-----+         |        |   (apps/voice, Python)  |
     |    |    |               |        | - LiveKit Agents        |
     |    |    +---------------+        | - Silero VAD            |
     |    |                             | - STT / LLM / TTS       |
     |    v                             +-------------------------+
     |  +-+------------------+
     |  |   Redis 7 Broker   |  (Rate limits, ARQ job queue, SSE/pub-sub)
     |  +---------+----------+
     |            |
     v            v
+----+------------+--+         +----------------------------------+
|  PostgreSQL 16 +   |<--------|   Async Worker (apps/api/worker) |
|  pgvector + FTS    |         | - Malware scan + OCR + Chunking  |
|                    |         | - Embedding + Hybrid Indexing    |
| - Domain Tables    |         | - Email / SMS / Outbound Voice   |
| - Institutional &  |         +----------------+-----------------+
|   Case RAG Corpora |                          |
| - Outbox / Jobs    |                          v
| - AI Control Plane |         +----------------+-----------------+
+--------------------+         | Private Object Storage (S3/MinIO)|
                               +----------------------------------+
```

---

## 2. Component Responsibilities & Boundaries

### 2.1 Core System (`apps/api` — Existing, Extended)
- Remains the **sole authority** for domain state transitions, RBAC, record-level ACLs, financial invariants, and audit logging.
- Hosts the **AI Control Plane** (`/api/v1/ai/...`) and **Internal Voice API** (`/api/v1/internal/voice/...`) as new route/service modules—reusing `get_db`, `AuditLog`, `BackgroundJob`, `Case`, `Complaint`, and `require_case_access`.

### 2.2 Redis-Backed Background Processing (`apps/api/app/worker.py` + Redis 7)
- **Existing `BackgroundJob` table** acts as the **transactional outbox** (written atomically inside the same DB transaction as domain mutations).
- **Redis 7** provides:
  1. Distributed rate limiting (replacing in-memory `AuthenticationRateLimiter`).
  2. Low-latency job dispatch via `arq` (or Redis Streams) triggered by outbox enqueue/relay, while `BackgroundJob` retains durable state, `idempotency_key`, `attempts`, `locked_at`, and `dead_letter` status.
- **Worker tasks (proposed):** `document_scan`, `document_extract_and_chunk`, `document_embed`, `institutional_index`, `email_notification`, `sms_notification`, `voice_outbound_dispatch`, `tts_briefing` (Linux-compatible TTS replacing Windows-only `sapi5`).

### 2.3 Two-Corpus Hybrid RAG (`pgvector` + PostgreSQL FTS)
- **Corpus 1: Institutional Legal Corpus** (`institutional_documents`, `institutional_chunks`):
  - *Advocates Act (Cap. 16)*, ACC procedural rules, jurisdiction guidelines, fee schedules, anonymized precedent summaries.
  - Shared read access for authorized staff (`ADMIN`, `REGISTRY_OFFICER`, `INVESTIGATOR`, `ADR_OFFICER`, `HUDUMA_STAFF`).
- **Corpus 2: Case Evidence Corpus** (`document_chunks` linked to `documents`, `complaint_id`, `case_id`):
  - Strictly scoped per `case_id` / `complaint_id`.
  - **Pre-retrieval ACL:** FastAPI resolves permitted `case_id`s via `require_case_access` / ownership queries *before* executing SQL vector + FTS queries with `WHERE case_id = ANY(:permitted_case_ids)`.
- **Hybrid Retrieval & Reranking:**
  1. Dense vector search (`pgvector` HNSW cosine similarity).
  2. Sparse keyword search (PostgreSQL `tsvector` + `plainto_tsquery` / `websearch_to_tsquery` GIN index).
  3. Reciprocal Rank Fusion (RRF) in SQL/Python.
  4. Optional reranking stage (local cross-encoder or approved external provider).
- **Source-Linked Citations:** Every chunk stores `document_id`, `document_version`, `page_number`, `char_start`, `char_end`, and `section_heading`. LLM outputs must return structured citations `[document_id, version, page_number, quote]`.

### 2.4 Separate Voice Runtime (`apps/voice` — Proposed New Service)
- Independent Python service using **LiveKit Agents** + **Silero VAD** + streaming STT/LLM/TTS.
- **Zero direct database or object storage access.** All data reads/writes go through authenticated HTTP calls to `/api/v1/internal/voice/...` on `apps/api`.
- **Supported Workflows (Non-Decisional Only):**
  1. Outbound clarification & ADR attendance reminders (triggered by `worker` within `Africa/Nairobi` business hours).
  2. Inbound complaint/case status lookup (requires `complaint_reference` + SMS OTP / caller verification).
  3. Assisted intake (creates `draft` complaint or `ComplaintResponse` tagged `source="voice_agent"`, `verified=False`).
  4. Human transfer (`SIP REFER` / LiveKit transfer) or callback scheduling.

### 2.5 AI Control Plane (Inside `apps/api`)
- Centralizes **Action Policy Tiers**, **Approval Workflows**, **Service Identities**, **Tool Contracts**, **Idempotency**, and **Audit**:
  - **Tier 1 (Autonomous Low-Risk):** RAG Q&A with citations, completeness pre-check, draft intake/notes (`verified=False`), status lookup.
  - **Tier 2 (Approval-Gated Sensitive):** Outbound voice calls/SMS/emails, AI-generated case briefings (`draft` -> human `approved`), ADR schedule proposals.
  - **Tier 3 (Prohibited):** Complaint acceptance/rejection/out-of-scope, case registration, investigator assignment, disciplinary findings, ADR outcomes, financial obligations/transactions/reconciliation.

---

## 3. Affected Files & Rollback Considerations

| Target Component | Existing Files Affected | New Files / Services | Rollback Consideration |
|---|---|---|---|
| **Infra & Docker** | `docker-compose.yml`, `.github/workflows/ci.yml`, `apps/api/requirements.txt` | `apps/voice/Dockerfile` | Keep `postgres` volume backward-compatible; `pgvector/pgvector:pg16` is a drop-in image for `postgres:16-alpine`. |
| **Worker & Redis** | `apps/api/app/worker.py`, `apps/api/app/core/rate_limit.py`, `apps/api/app/core/config.py` | `apps/api/app/services/queue.py` | Feature-flag Redis dispatch; fallback to DB polling if Redis is degraded. |
| **RAG & Documents** | `apps/api/app/services/documents.py`, `apps/api/app/services/storage.py`, `apps/api/app/services/ai.py` | `apps/api/app/services/rag.py`, `apps/api/app/services/embeddings.py`, `apps/api/app/api/routes/rag.py` | Additive tables (`document_chunks`, `institutional_*`); existing `Document.extracted_text` remains intact. |
| **AI Control Plane** | `apps/api/app/api/routes/auth.py` (`record_audit`), `apps/api/app/models/models.py` | `apps/api/app/services/ai_policy.py`, `apps/api/app/api/routes/ai_control.py` | Additive tables; existing routes continue operating unchanged. |
| **Voice Integration** | `apps/api/app/main.py`, `apps/api/app/core/config.py` | `apps/api/app/api/routes/voice_internal.py`, `apps/api/app/api/routes/voice_webhooks.py`, `apps/voice/` | Decoupled service; can be disabled via `VOICE_ENABLED=false` without affecting web/API. |

---

## 4. Phase 1 Implementation Status & Measured Baseline

**Implemented in Branch `feat/phase-1-ai-rag-foundation`:**
- **Provider Abstraction (`apps/api/app/services/ai.py`):** `LLMProvider`, `EmbeddingProvider`, `RerankProvider`, `OllamaLLMProvider`, `OllamaEmbeddingProvider`, `LocalHashEmbeddingProvider`, `LexicalOverlapRerankProvider`, `NoopRerankProvider`, and `ProviderHealthStatus`.
- **Document Provenance (`apps/api/app/services/documents.py`):** `extract_document_with_provenance` and `chunk_extracted_document` preserving `sha256`, `page_number`, `paragraph_index`, `char_start`, `char_end`, `extraction_method`, and `extraction_confidence`.
- **pgvector + FTS Schema (`20261208_0009`):** `institutional_documents`, `institutional_chunks`, `document_chunks` with `Vector(384)`, `TSVECTOR` generated columns, HNSW + GIN indexes, and `documents` provenance/versioning columns.
- **Retrieval & Citations (`apps/api/app/services/rag.py`, `apps/api/app/services/citations.py`):** Pre-retrieval SQL ACLs (`resolve_permitted_scopes`), `semantic_search`, `lexical_search`, `hybrid_search` (RRF + rerank), `validate_citations`, and `generate_grounded_answer` with abstention and prompt-injection delimiting.
- **Wapzen Isolation:** Documented in [wapzen-integration-assessment.md](file:///c:/Users/rickm/Downloads/Terracase/docs/ai/wapzen-integration-assessment.md).

**Measured Local Baseline (Synthetic 5-Page PDF, \$0 External API Cost):**
- PDF provenance extraction + chunking (5 pages, 5 chunks): **28.55 ms**
- `LocalHashEmbeddingProvider` (5 × 384-dim vectors): **17.54 ms**
- **Pending Live PostgreSQL Gate:** `test_phase1_rag_postgres.py` and migration `20261208_0009` require a running `pgvector/pgvector:pg16` instance (`docker compose up -d postgres` or CI).
