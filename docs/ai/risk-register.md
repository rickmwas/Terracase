# TerraCase AI Architecture — Risk Register

**Status:** Pre-Implementation Risk Assessment  
**Constraint:** Mitigations must preserve existing domain integrity and never weaken authorization.

---

| ID | Risk | Likelihood | Impact | Existing Code / Gap Evidence | Mitigation |
|---|---|---|---|---|---|
| **R1** | **Cross-case evidence leakage in RAG** | Medium | Critical | No RAG exists yet; `cases.py` uses `require_case_access` per endpoint. | Enforce pre-retrieval ACL resolution in FastAPI; pass `WHERE case_id = ANY(:permitted_case_ids)` in SQL; automated isolation tests. |
| **R2** | **AI executes consequential legal/financial decision** | Low | Critical | `ai.py` currently only returns `StructuredAssessment`; no tool router exists yet. | Hard-code Tier 3 prohibitions in `ai_policy.py` (no AI tool or service principal can mutate case status, ADR outcome, or finance). |
| **R3** | **Duplicate active investigator or accepted settlement under concurrency** | High | High | `case_assignments` lacks partial unique index (`models.py:146`); `assign_case` does not lock `Case` row (`cases.py:218`). | Add partial unique indexes in migration `0008` and lock parent `Case` row with `with_for_update()`. |
| **R4** | **SQLite test suite masks PostgreSQL failures** | High | High | `tests/conftest.py` uses `sqlite+aiosqlite:///:memory:`; `investigations.py:45` passes `case_id: str` to `db.get(Case, ...)`. | Fix `UUID` types; run CI `pytest` against PostgreSQL 16 (`pgvector/pgvector:pg16`). |
| **R5** | **Malicious or spoofed file upload ingested into RAG** | Medium | High | `complaints.py:244` only checks `file.content_type` header; `malware_scan_status` stays `"pending"`. | Add magic-byte validation + ClamAV scan worker; block extraction, chunking, and downloads unless `malware_scan_status == "clean"`. |
| **R6** | **Stalled background jobs & Linux TTS failure** | High | Medium | `worker.py` has no `locked_at` lease timeout; `process_audio_briefing` fails if `os.name != "nt"`. | Add job lease timeout/recovery, Redis-backed `arq` queue, and Linux-compatible TTS provider. |
| **R7** | **External AI/Voice PII exposure (Kenya DPA 2019)** | Medium | Critical | `AI_EXTERNAL_PROCESSING_APPROVED=false` by default (`config.py:26`), but no PII redactor exists if enabled. | Keep `AI_EXTERNAL_PROCESSING_APPROVED=false` by default; require PII redaction or self-hosted/VPC models for case evidence and voice. |
| **R8** | **SIP / LiveKit telephony latency or webhook spoofing** | Medium | High | No voice runtime or webhook verification exists yet. | Require LiveKit/SIP PoC before rollout; verify webhook signatures + store `event_id` in `voice_webhook_events`; enforce < 800ms turn latency and DTMF `0` human fallback. |
| **R9** | **In-memory rate limiter bypassed in multi-worker prod** | High | Medium | `core/rate_limit.py` uses process-local `defaultdict(deque)`. | Replace with Redis-backed distributed rate limiter before enabling multi-worker API or voice webhooks. |
| **R10** | **Audit log tampering or missing read/mutation diffs** | Medium | High | `record_audit` (`auth.py:49`) leaves `previous_values`/`new_values` `None`; document downloads are unaudited. | Populate before/after diffs, audit all sensitive reads/downloads and RAG queries, and add append-only DB trigger on `audit_logs`. |
