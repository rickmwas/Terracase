# TerraCase — Wapzen Technical Integration Assessment (Phase 1)

**Status:** Isolation & Technical Assessment Only (No Wapzen Integration Implemented)  
**Architectural Rule:** Wapzen is an external experimental voice platform, **not** TerraCase's AI brain. All domain rules, RAG retrieval, and authorization remain inside FastAPI (`apps/api`) and PostgreSQL.

---

## 1. Assessment Scope & Verification Gap

Per TerraCase engineering constraints, **no Wapzen API compatibility is claimed without a verified vendor specification and working integration test**. Before any PoC, the following vendor capabilities must be verified from official Wapzen documentation and a sandbox account:

| Capability Area | Required Engineering Verification | TerraCase Integration Requirement |
|---|---|---|
| **Outbound Calling Capabilities** | Supported PSTN regions (specifically Kenya `+254`), concurrent call limits, caller ID / CLI registration, and quiet-hour controls. | Outbound calls must only originate from `worker.py` after checking `Africa/Nairobi` business hours and user `preferred_communication`. |
| **External API Call Origination** | Whether a REST/gRPC endpoint exists to trigger an outbound call with custom metadata (`call_session_id`, `language`, `template_id`), and its idempotency guarantees. | Must accept an `idempotency_key` so worker retries never double-dial a complainant. |
| **Available Call Webhooks** | Event types (`ringing`, `answered`, `completed`, `failed`, `no_answer`, `dtmf`), retry policy, and cryptographic signature header (HMAC-SHA256 / JWT). | FastAPI webhook endpoint must verify cryptographic signatures and deduplicate `event_id` in `voice_webhook_events`. |
| **Transcript & Recording Export** | Whether post-call transcripts and audio recordings are pushed via webhook or pulled via API, and in what format (JSON with speaker diarization, timestamps, language). | Store transcripts in private object storage (`storage_key`), never in unauthenticated public URLs. |
| **Tool API Authentication** | How Wapzen authenticates when invoking external tool endpoints during a live call (Bearer API key, OAuth2 client credentials, HMAC, or mTLS). | Wapzen must call only scoped internal endpoints (`/api/v1/internal/voice/...`) using a dedicated `ServicePrincipal` credential—never direct DB access. |
| **Data Handling & Retention** | Vendor data residency, audio/transcript retention period, sub-processors (STT/LLM/TTS), and Kenya Data Protection Act (2019) compliance. | Prohibit sending unredacted case evidence to Wapzen; restrict experimental calls to synthetic data and an independent test phone number. |

---

## 2. Sandbox & Experimentation Rules

1. **Synthetic Data Only:** Use only synthetic complaint references (e.g., `ACC-TEST-0001`), synthetic names, and an independent test phone number.
2. **No Case Evidence Exposure:** Wapzen tools may only read non-sensitive status summaries (after caller verification) or submit unverified intake drafts (`verified=False`).
3. **Human Escalation:** Every call flow must support immediate transfer or callback request to Registry/Huduma staff.
4. **Go/No-Go Gate:** If Wapzen lacks cryptographic webhook verification, API call origination, or acceptable Kenya DPA retention guarantees, proceed directly with the self-hosted **LiveKit Agents + Africa's Talking / Twilio SIP** architecture documented in [target-architecture.md](file:///c:/Users/rickm/Downloads/Terracase/docs/ai/target-architecture.md).
