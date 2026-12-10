# TerraCase AI Foundation — Consolidated Execution Report

**Date:** 2026-12-09  
**Branch:** `feat/phase-1-ai-rag-foundation`  
**Overall status:** Validated local engineering foundation; **not production-ready**.

## Executive summary

The branch now contains a local-first RAG foundation, deterministic case-intelligence analyses, an initial AI control plane, and a synthetic voice sandbox. The most important security boundary is fail-closed: a case document must have a clean malware-scan status before it can be indexed or used by case intelligence. There is no malware scanner connected yet, so newly uploaded, unscanned documents remain blocked rather than becoming AI evidence.

Final local verification used a disposable PostgreSQL 16 + pgvector container:

- Alembic `upgrade head`: passed.
- Alembic `check`: passed; no model/schema drift.
- Combined API suite: **78 passed, 2 skipped**.
- PostgreSQL integration tests: **8 passed**.
- One Starlette/httpx deprecation warning remains; it did not fail tests.
- The disposable PostgreSQL container was removed after verification.

The suite verifies code and synthetic flows. It does **not** establish semantic model quality, production security, real telephony, or completion of the full upload-to-follow-up workflow.

## Current capability status

| Area | Implemented and verified | Status and remaining boundary |
|---|---|---|
| **Embeddings and retrieval** | Local FastEmbed multilingual model is the default (`sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, 384 dimensions). Ollama embedding support remains available. Hash embeddings are restricted to test environments. PostgreSQL has vector and full-text indexes; retrieval includes ACL scoping, active/current-version filters, RRF, and optional reranking. | **Pipeline verified; model quality not benchmarked.** The PostgreSQL evaluation uses deterministic hash vectors, not the multilingual semantic model. No measured English/Kiswahili/code-switching recall, quality threshold, latency, or model download was recorded. Embedding model/version metadata prevents mixing incompatible spaces during retrieval, but changing model/version still requires an explicit re-embedding strategy. |
| **Citations and grounding** | RAG answer validation checks that cited documents were retrieved, versions and pages match, and quoted text occurs verbatim in retrieved content. Findings with missing or invalid citations cause abstention. A separate support check rejects claims with no meaningful token overlap. Tests cover fabricated, stale, and authentic-but-unsupported citations. | **Provenance is stronger than semantic verification.** Claim support uses lexical overlap, not entailment or expert review; overlapping terms can still fail to prove a claim. Citation payloads do not consistently expose exact source offsets, and case-analysis citations currently omit page numbers. |
| **Document ingestion** | Existing background worker extracts PDFs, text, images, and DOCX with page/paragraph provenance, chunks content, embeds it, persists chunks, and marks processing complete only after successful indexing. Chunk updates are idempotent, with database uniqueness constraints. Failed jobs retry. Indexing and case analysis now independently require clean scan state; search excludes non-clean documents. | **Fail-closed, but not end-to-end operational.** No malware scanner or scan-approval workflow is integrated, so a new document remains pending/blocked until an external process can mark it clean. Do not mark documents clean manually in production without a real scan. The worker does not yet provide lease-based recovery for jobs stranded in `processing`. |
| **Case Intelligence** | Five result types exist: summary, chronology, comparison, potential inconsistencies, and information gaps. Results are stored with analysis/case IDs, citations, uncertainty, limitations, and mandatory human review. Access is case-authorized and audited. | **Preliminary deterministic extraction, not an AI analyst.** Summaries quote document openings; chronology sorts displayed date strings; comparison/inconsistency checks are literal date/amount patterns; information gaps mainly detect missing extraction. It does not robustly compare complaint allegations with advocate responses, detect missing referenced documents or unanswered questions, or establish semantic support. Page-level evidence is not yet attached to these outputs. |
| **AI Control Plane** | A typed tool catalogue defines action levels L1/L2/L3. Proposals, approval records, idempotency checks, kill switches, audit events, and approval-gated execution exist. L1 analysis can execute; L2 note creation requires approval; L3 status change has no handler and remains prohibited. | **Governed tool/action foundation, not a fully agentic runtime.** Identities are scoped to a user and case; they are not independent machine/service principals. Routes use user authentication; scoped service JWTs, signed machine credentials, and agent-to-API authentication are absent. There is no autonomous LLM tool-call loop or policy-driven workflow scheduler. Models cannot independently elevate their permissions, but the code does not yet provide the requested machine-identity boundary. |
| **Voice and Wapzen** | Provider interface, mock provider, synthetic call orchestration, consent/eligibility checks, Nairobi weekday calling hours, bounded retries, idempotency, verification-gated tools, callback/transfer/end actions, and webhook deduplication are implemented and covered by tests. Wapzen operations fail closed when undocumented/unverified. | **No live voice call is currently possible through the verified integration.** Wapzen API-triggered calls, webhooks, tool calls, transcript access, and authentication have not been independently verified against current official vendor documentation or a sandbox account. The mock provider verifies orchestration logic, not audio, ASR/TTS, English/Kiswahili conversation quality, interruptions, or PSTN behavior. |
| **Automation and workflow** | The existing database-backed worker processes queued jobs with bounded retries and idempotency. Document extraction/indexing and synthetic voice job logic have tests. | **The requested full automation chain is incomplete.** Case-gap analysis does not yet create a workflow proposal/task automatically; outbound voice dispatch is not connected as a durable background job; no complete API workflow proves upload → scan → index → analysis → approval → mock call → response → officer review. The voice API currently uses the Wapzen adapter for scheduling/dispatch, so the mock path is testable in code but not yet a complete API-driven demo. |

## Ingestion lifecycle and safety behavior

The intended path is:

`Upload → malware scan → extraction with provenance → chunking → embedding → PostgreSQL persistence → index verification → READY`

In the current implementation, document extraction/indexing is connected to the existing worker. The final state is represented by completed processing/extraction plus `retrieval_status="indexed"` rather than a separate `READY` status. Chunk persistence is repeatable and unique by document/chunk index. Superseded documents are deactivated and excluded from retrieval. Case ACLs are applied before case-evidence retrieval.

The missing stage is malware scanning. The worker rejects any case document whose scan state is not `clean`, and both direct indexing and Case Intelligence now enforce the same rule. This is intentionally safer than pretending scanning exists; it also means ingestion cannot complete for new files until a real scanner/approval integration is supplied.

## Agentic, voice, and automation assessment

The safest current description is **“AI-assisted, policy-governed sandbox,” not “autonomous case agent.”** The control plane provides the beginnings of an agent execution boundary: typed contracts, policy tiers, approval records, idempotency, kill switches, and audit history. The case-analysis implementation itself is deterministic and does not invoke an LLM. There is no service-principal authentication for an independent agent, and no workflow engine connecting an AI finding to a permitted follow-up.

Voice is similarly a **synthetic orchestration prototype**, not a conversational product. The adapter boundary is useful and the Wapzen adapter correctly refuses unsupported operations. The mock provider demonstrates call state, verification, tool outcomes, retries, and deduplication, but it does not demonstrate speech recognition, generated speech, bilingual understanding, or a real recipient call. No complainant data or real case evidence should be sent to a voice vendor.

Recommended order before expanding autonomy:

1. Integrate and test a malware scanner, including failure/quarantine paths; keep ingestion blocked until it is operational.
2. Add machine identities with narrowly scoped credentials and auditable revocation; keep user and service authentication separate.
3. Make L3 prohibitions and L2 approvals enforceable at the shared execution boundary, not only in route/UI logic. Add concurrency tests for proposal approval/execution.
4. Build a deterministic workflow that converts an approved information gap into an L2 communication proposal; require a human approval and retain the evidence that motivated it.
5. Add an explicit development-only mock-provider selection plus API-level workflow/outcome inspection. Keep Wapzen disabled until official capabilities and signatures are verified.
6. Add multilingual retrieval and citation-support evaluations using labelled synthetic English, Kiswahili, and code-switched queries; record recall@k, citation accuracy, abstention rate, and latency before selecting a production model.
7. Improve provenance through page-aware case analysis and source offsets; replace or supplement lexical claim-support checks with a calibrated verifier plus human review.

## Database migrations

- `20261208_0008`: database integrity indexes.
- `20261208_0009`: pgvector, full-text search, document provenance, and RAG corpora.
- `20261208_0010_rag_hardening`: unique chunk indexes for idempotent indexing.
- `20261208_0011_case_ai`: case-analysis and control-plane records. The revision identifier was shortened to fit Alembic's default 32-character version column.
- `20261208_0012_voice_sandbox`: synthetic voice jobs, sessions, tool executions, callbacks, and deduplicated webhook events.
- `20261208_0013_merge_ai_heads`: merges the parallel RAG, control-plane, and voice migrations into one head.

All migrations applied successfully to a fresh PostgreSQL 16 + pgvector database, and Alembic schema comparison reported no drift.

## Files changed in the final stabilization pass

- `apps/api/app/core/config.py` — enforce hash embeddings as test-only in all environments.
- `apps/api/app/models/models.py` — align the voice-job requester relationship and delete behavior with the mapped schema.
- `apps/api/app/services/rag.py` — block direct indexing of unscanned documents and require clean scan state in retrieval.
- `apps/api/app/api/routes/case_ai.py` — only include clean, successfully extracted/indexed current documents in analyses.
- `apps/api/tests/test_phase1_rag_unit.py` and `apps/api/tests/test_case_ai_control_plane.py` — add scan-gate and analysis-input filtering regression tests.
- `apps/api/requirements.txt` — add `tzdata` for portable Africa/Nairobi timezone support.
- `apps/api/migrations/versions/20261208_0011_case_ai_control_plane.py` and `20261208_0013_merge_ai_heads.py` — use a PostgreSQL-compatible migration revision ID and update its merge reference.

## Final verdict

**Are we okay?** The current local foundation is internally testable and its API suite, PostgreSQL migrations, and schema parity check pass. It is suitable for continued synthetic development and review on the feature branch.

**Not okay to call production-ready:** malware scanning is absent; multilingual embedding quality is unmeasured; case-intelligence support/page citations are limited; machine/service identities and a real agent runtime are not implemented; Wapzen calling is unverified and disabled; and the full automated case-to-communication workflow is not yet integrated.
