# TerraCase AI Architecture — Data Model Proposal

**Status:** Proposed Schema Additions & Invariant Fixes (No Migrations Applied Yet)  
**Current Alembic Head:** `20261205_0007` ([20261205_0007_background_job_retry_schedule.py](file:///c:/Users/rickm/Downloads/Terracase/apps/api/migrations/versions/20261205_0007_background_job_retry_schedule.py))

---

## 1. Existing Models Requiring Invariant & Provenance Updates

### 1.1 Concurrency & Integrity Fixes on Existing Tables
1. **`case_assignments`** ([models.py:135-146](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/models/models.py#L135-L146))
   - **Gap:** Only has `UniqueConstraint("case_id", "user_id", name="uq_case_assignment")`. Allows two concurrent transactions to insert two `active=True` rows for different investigators.
   - **Proposed Migration:** Add partial unique index:
     `CREATE UNIQUE INDEX uq_case_assignments_one_active ON case_assignments (case_id) WHERE active = true;`
2. **`settlement_agreements`** ([models.py:373-383](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/models/models.py#L373-L383))
   - **Gap:** No DB constraint preventing multiple `"accepted"` agreements per `referral_id`.
   - **Proposed Migration:** Add partial unique index:
     `CREATE UNIQUE INDEX uq_settlement_one_accepted_per_referral ON settlement_agreements (referral_id) WHERE status = 'accepted';`
3. **`background_jobs`** ([models.py:473-482](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/models/models.py#L473-L482))
   - **Proposed Columns:** `payload_json (Text | JSONB)`, `locked_at (DateTime TZ)`, `locked_by (String(100))`, `max_attempts (Integer, default=3)`, `dead_lettered_at (DateTime TZ)`.
   - **Proposed Index:** `ix_background_jobs_status_next_attempt` on `(status, next_attempt_at)`.
4. **`documents`** ([models.py:149-165](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/models/models.py#L149-L165))
   - **Proposed Columns:** `sha256 (String(64), index=True)`, `page_count (Integer)`, `supersedes_document_id (UUID FK -> documents.id)`, `is_current (Boolean, default=True)`, `ocr_confidence (Numeric(5,2))`, `scanned_at (DateTime TZ)`.
5. **`complaint_responses` & `investigation_notes`** ([models.py:255-261](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/models/models.py#L255-L261), [models.py:304-309](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/models/models.py#L304-L309))
   - **Proposed Columns:** `source (String(30), default="web")` (e.g., `"web"`, `"voice_agent"`), `verified (Boolean, default=True)` (voice-created drafts default to `False`).
6. **`audit_logs`** ([models.py:189-199](file:///c:/Users/rickm/Downloads/Terracase/apps/api/app/models/models.py#L189-L199))
   - **Proposed Columns:** `actor_type (String(20), default="user")` (`"user"`, `"service"`, `"system"`), `service_principal_id (UUID FK nullable)`.
   - **Proposed DB Rule:** PostgreSQL `BEFORE UPDATE OR DELETE` trigger raising an exception to enforce append-only immutability.

---

## 2. Proposed New Tables for RAG (`pgvector` + FTS)

> **Prerequisite:** PostgreSQL extension `vector` (`CREATE EXTENSION IF NOT EXISTS vector;`).  
> **Note on SQLite Tests:** `tests/conftest.py` uses SQLite in-memory; RAG/vector migrations and tests must run against PostgreSQL 16 (`pgvector/pgvector:pg16`).

### 2.1 `institutional_documents` & `institutional_chunks` (Corpus 1 — Public/Staff Legal Knowledge)
- **`institutional_documents`**:
  - `id (UUID PK)`, `title (String(255))`, `doc_type (String(50))` (`statute`, `rule`, `guideline`, `precedent_summary`), `citation_code (String(120))` (e.g., `Cap. 16 s.60`), `version (Integer)`, `is_active (Boolean)`, `storage_key (String(1024))`, `sha256 (String(64))`, `published_at (DateTime TZ)`, `uploaded_by_id (UUID FK -> users.id)`, `created_at`, `updated_at`.
- **`institutional_chunks`**:
  - `id (UUID PK)`, `institutional_document_id (UUID FK ON DELETE CASCADE)`, `document_version (Integer)`, `page_number (Integer nullable)`, `section_heading (String(255))`, `chunk_index (Integer)`, `char_start (Integer)`, `char_end (Integer)`, `content (Text)`, `embedding (vector(1536))` (or configurable dimension), `search_tsv (TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', content)) STORED)`, `is_active (Boolean, default=True)`, `created_at`.
  - **Indexes:** HNSW index on `embedding` (`vector_cosine_ops`), GIN index on `search_tsv`, B-tree on `(institutional_document_id, is_active)`.

### 2.2 `document_chunks` (Corpus 2 — Strictly Scoped Case Evidence)
- **Columns:**
  - `id (UUID PK)`, `document_id (UUID FK -> documents.id ON DELETE CASCADE)`, `complaint_id (UUID FK -> complaints.id ON DELETE CASCADE, indexed)`, `case_id (UUID FK -> cases.id ON DELETE CASCADE, nullable, indexed)`, `document_version (Integer, default=1)`, `page_number (Integer nullable)`, `chunk_index (Integer)`, `char_start (Integer)`, `char_end (Integer)`, `content (Text)`, `metadata_json (JSONB)`, `embedding (vector(1536))`, `search_tsv (TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', content)) STORED)`, `is_active (Boolean, default=True)`, `created_at`.
- **Indexes:**
  - `ix_document_chunks_case_active` on `(case_id, is_active)`
  - `ix_document_chunks_complaint_active` on `(complaint_id, is_active)`
  - HNSW index on `embedding` (`vector_cosine_ops`)
  - GIN index on `search_tsv`
- **Security Invariant:** Every query against `document_chunks` MUST include `WHERE case_id = ANY(:permitted_case_ids)` (or `complaint_id = ANY(:permitted_complaint_ids)`) and `is_active = true` and join/check `documents.malware_scan_status = 'clean'`.

---

## 3. Proposed New Tables for AI Control Plane

### 3.1 `service_principals`
- `id (UUID PK)`, `name (String(100), unique)` (e.g., `livekit-voice-agent`, `rag-worker`), `role_scope (String(100))`, `allowed_scopes (JSONB)`, `key_hash (String(64))` / public key PEM, `is_active (Boolean)`, `last_used_at (DateTime TZ)`, `created_at`, `updated_at`.

### 3.2 `ai_action_requests`
- `id (UUID PK)`, `actor_type (String(20))`, `actor_user_id (UUID FK nullable)`, `service_principal_id (UUID FK nullable)`, `action_type (String(80))`, `policy_tier (String(20))` (`autonomous`, `approval_gated`, `prohibited`), `entity_type (String(50))`, `entity_id (UUID nullable)`, `idempotency_key (String(120), unique)`, `input_payload_json (JSONB)`, `status (String(30))` (`pending_approval`, `approved`, `rejected`, `executed`, `failed`, `blocked`), `approved_by_id (UUID FK nullable)`, `approved_at (DateTime TZ nullable)`, `rejection_reason (Text nullable)`, `executed_at (DateTime TZ nullable)`, `result_json (JSONB nullable)`, `error_message (String(500) nullable)`, `created_at`, `updated_at`.

### 3.3 `ai_tool_executions`
- `id (UUID PK)`, `action_request_id (UUID FK nullable)`, `tool_name (String(100))`, `caller_service (String(100))`, `case_id (UUID nullable)`, `complaint_id (UUID nullable)`, `idempotency_key (String(120), unique)`, `status (String(30))`, `latency_ms (Integer)`, `citations_json (JSONB nullable)`, `created_at`.

---

## 4. Proposed New Tables for Voice Runtime

### 4.1 `voice_call_sessions`
- `id (UUID PK)`, `livekit_room_name (String(150), unique)`, `sip_call_id (String(150), nullable, index)`, `direction (String(20))` (`inbound`, `outbound`), `complaint_id (UUID FK -> complaints.id nullable, index)`, `case_id (UUID FK -> cases.id nullable, index)`, `phone_hash (String(64), index)`, `language (String(10))` (`en`, `sw`), `state (String(30))` (`queued`, `dialing`, `connected`, `consent_granted`, `consent_declined`, `transferred`, `completed`, `failed`, `no_answer`), `consent_recorded (Boolean, default=False)`, `consent_at (DateTime TZ nullable)`, `started_at (DateTime TZ nullable)`, `ended_at (DateTime TZ nullable)`, `duration_seconds (Integer nullable)`, `outcome (String(50) nullable)`, `transcript_storage_key (String(1024) nullable)`, `created_at`, `updated_at`.

### 4.2 `voice_callback_requests`
- `id (UUID PK)`, `call_session_id (UUID FK -> voice_call_sessions.id nullable)`, `complaint_id (UUID FK nullable)`, `phone_encrypted (Text)`, `preferred_window (String(50))`, `reason (Text)`, `status (String(30))` (`open`, `assigned`, `completed`), `assigned_to_id (UUID FK -> users.id nullable)`, `created_at`, `updated_at`.

### 4.3 `voice_webhook_events` (Idempotency & Replay Protection)
- `id (UUID PK)`, `provider (String(30))` (`livekit`, `africas_talking`, `twilio`), `event_id (String(150), unique)`, `event_type (String(80))`, `payload_json (JSONB)`, `processed_at (DateTime TZ)`, `created_at`.

---

## 5. Migration & Rollback Strategy

- **Migration Order:**
  1. `0008_db_invariants_and_audit_immutability`: partial unique indexes on `case_assignments` and `settlement_agreements`, `background_jobs` lease columns, `documents` provenance columns, `audit_logs` immutability trigger.
  2. `0009_pgvector_and_rag_corpora`: `CREATE EXTENSION IF NOT EXISTS vector`, `institutional_documents`, `institutional_chunks`, `document_chunks` + HNSW/GIN indexes.
  3. `0010_ai_control_plane`: `service_principals`, `ai_action_requests`, `ai_tool_executions`, `source`/`verified` columns on `complaint_responses`/`investigation_notes`.
  4. `0011_voice_sessions_and_webhooks`: `voice_call_sessions`, `voice_callback_requests`, `voice_webhook_events`.
- **Rollback:** All new tables and columns are additive. Each migration provides a clean `downgrade()` dropping indexes/tables/columns in reverse order. Existing domain tables (`complaints`, `cases`, `financial_*`, `adr_*`) continue functioning if AI/Voice migrations are rolled back.
