# Wave V — Voice Agent Implementation Plan

**Scope:** LiveKit WebRTC voice agent, $0 stack, real browser calls, Kenya DPA consent.  
**Last researched:** 2026-12-10  
**Foundation:** Tracks 1–4 complete (security, worker, API, CI). Wave R (RAG) complete.

---

## Stack (confirmed from official LiveKit docs)

| Layer | Package / Tool | Notes |
|---|---|---|
| **LiveKit server** | `livekit/livekit-server` Docker image | Config via YAML, `keys: {KEY: SECRET}` |
| **Agent framework** | `livekit-agents[groq]~=1.8` | `AgentSession` + `Agent` + `cli.run_app` pattern |
| **STT** | `livekit-plugins-groq` → `groq.STT(model="whisper-large-v3-turbo")` | Free tier, 7,200 audio-sec/day |
| **LLM** | `livekit-plugins-groq` → `groq.LLM(model="llama-3.3-70b-versatile")` | Free tier, 1,000 req/day on 70B; use `llama-3.1-8b-instant` for lower latency |
| **TTS (Kokoro)** | Kokoro-FastAPI + `livekit-plugins-openai` → `openai.TTS(model="kokoro", base_url="http://kokoro:8880/v1")` | Requires Kokoro-FastAPI sidecar in docker-compose |
| **TTS (fallback)** | `edge-tts` via a thin wrapper or `openai.TTS` pointed at an edge-tts server | Fallback when Kokoro is unavailable |
| **VAD / turn detection** | Built into `livekit-agents` (Silero VAD, turn detector) | No separate setup needed |
| **Token API** | `livekit-api` Python package | `AccessToken.with_identity().with_grants(VideoGrants).to_jwt()` |
| **Frontend** | `@livekit/components-react` + `livekit-client` | `LiveKitRoom` + `RoomAudioRenderer` + `useVoiceAssistant` |

---

## V1 — Un-sandbox the voice service (`VOICE_REAL_MODE`)

### What's wrong now
`check_call_eligibility` in `voice.py` hard-rejects any reference not starting with `ACC-TEST-`. Every real complaint reference is blocked.

### Changes
**`apps/api/app/core/config.py`** — add:
```python
voice_real_mode: bool = False      # true = accept real complaint references
voice_service_secret: str = "change-voice-service-secret"  # service JWT signing key
livekit_url: str = "ws://localhost:7880"
livekit_api_key: str = "terracase"
livekit_api_secret: str = "change-livekit-secret"
```

**`apps/api/app/services/voice.py`** — modify `check_call_eligibility`:
```python
def check_call_eligibility(..., is_synthetic: bool, settings=None) -> None:
    config = settings or get_settings()
    if not config.voice_real_mode:
        # Synthetic-only mode (CI / sandbox)
        if not is_synthetic or not reference.startswith(SYNTHETIC_REFERENCE_PREFIX):
            raise VoiceEligibilityError("Voice sandbox accepts synthetic test references only")
    # In real mode: accept any reference — the caller's identity is verified
    # by the room token (V3) and OTP (V6), not by reference prefix.
    ...
```

Also add `production_startup_validation` check: reject `voice_service_secret == "change-voice-service-secret"` when `APP_ENV=production`.

**Done when:** With `VOICE_REAL_MODE=true`, scheduling a call for a real complaint reference passes eligibility; `VOICE_REAL_MODE=false` (default) still makes all existing synthetic tests pass unchanged.

---

## V2 — LiveKit server in docker-compose

### Changes
**`apps/voice-agent/livekit.yaml`** (new):
```yaml
port: 7880
log_level: info
rtc:
  port_range_start: 50000
  port_range_end: 60000
  use_external_ip: false     # localhost-only for dev; set true for cloud
keys:
  terracase: change-livekit-secret   # overridden via env in docker-compose
```

**`docker-compose.yml`** — add:
```yaml
livekit:
  image: livekit/livekit-server:latest
  command: --config /etc/livekit/livekit.yaml
  ports:
    - "7880:7880"
    - "50000-50010:50000-50010/udp"   # small range for local dev
  volumes:
    - ./apps/voice-agent/livekit.yaml:/etc/livekit/livekit.yaml
  environment:
    LIVEKIT_KEYS: "terracase: ${LIVEKIT_API_SECRET:-change-livekit-secret}"
```

**`.env` / `apps/api/.env`** — add:
```
LIVEKIT_URL=ws://localhost:7880
LIVEKIT_API_KEY=terracase
LIVEKIT_API_SECRET=change-livekit-secret
```

**Done when:** `docker compose up livekit` starts; `curl http://localhost:7880` returns a LiveKit response.

---

## V3 — Room-token endpoint + call-link notification

### Changes
**`apps/api/requirements.txt`** — add `livekit-api>=0.7,<1`

**`apps/api/app/api/routes/voice.py`** — add two endpoints:

`POST /api/v1/voice/rooms` (complainant-authenticated):
```
1. Verify user owns an active voice session for their complaint
   OR: create a new VoiceCallJob + VoiceCallSession (room_id = uuid)
2. Mint a LiveKit token:
   AccessToken(api_key, api_secret)
     .with_identity(str(user.id))
     .with_name(user.full_name)
     .with_metadata(json.dumps({"session_id": str(session.id), "complaint_ref": ref}))
     .with_grants(VideoGrants(room=room_name, room_join=True, can_publish=True, can_subscribe=True))
     .to_jwt()
3. Return {token, livekit_url, room_name, session_id}
```

`GET /api/v1/voice/rooms/{room_name}/status` (service-authenticated or complainant):
```
Return {session_id, state, outcome} for the room — used by the join page to poll.
```

**`apps/api/app/core/security.py`** — add `create_service_token()` and `verify_service_token()` using `voice_service_secret` (separate key from JWT_SECRET_KEY):
```python
def create_service_token(scope: str) -> str:
    """Short-lived token for voice-agent → TerraCase API calls."""
    expires = datetime.now(timezone.utc) + timedelta(hours=1)
    payload = {"sub": "voice-service", "scope": scope, "exp": expires}
    return jwt.encode(payload, settings.voice_service_secret, algorithm=settings.jwt_algorithm)
```

**`apps/web/src/app/voice/[sessionId]/page.tsx`** (new):
- Server component that calls `GET /api/v1/voice/rooms/{sessionId}/status`
- If active: renders a `LiveKitRoom` component with the token from `POST /api/v1/voice/rooms`
- Pre-join screen shows the DPA consent notice before starting audio
- Uses `@livekit/components-react`: `LiveKitRoom`, `RoomAudioRenderer`, `useVoiceAssistant`

**Done when:** A logged-in complainant visits `/voice/{sessionId}`, receives a token, and the LiveKit room connect call succeeds (audio device prompt appears).

---

## V4 — Voice agent service (the pipeline)

### New directory: `apps/voice-agent/`

**File structure:**
```
apps/voice-agent/
├── agent.py          # entrypoint + AgentSession wiring
├── tools.py          # TerraCase tool functions (function_tool)
├── Dockerfile
├── requirements.txt
└── .env.example
```

### `requirements.txt`
```
livekit-agents[groq]~=1.8
livekit-plugins-openai~=1.8   # for Kokoro TTS via OpenAI-compat endpoint
httpx>=0.28,<1
python-dotenv>=1.0
```

### `agent.py` — full pipeline
```python
from livekit.agents import Agent, AgentSession, JobContext, WorkerOptions, cli
from livekit.plugins import groq, openai as lk_openai
from tools import get_tools

SYSTEM_PROMPT = """
You are TerraCase Voice, an automated assistant for the Advocates Complaints Commission.
You help complainants check complaint status and record information responses by phone.

RULES (never break these):
1. At the start of every session, play the consent disclosure and wait for the caller
   to say "yes" or "I agree" before collecting any data. If they decline, end the call.
2. Before revealing any case information, verify the caller using their complaint
   reference number and the 6-digit OTP they received.
3. Never provide legal advice, make eligibility decisions, or discuss internal
   investigator notes.
4. If you are unsure, say "Let me connect you to a registry officer" and call
   the request_human_transfer tool.
5. All responses are unverified and for guidance only.

DISCLOSURE (say this first, word-for-word):
"This is an automated assistant from the Advocates Complaints Commission.
This call is recorded for case support. Do you agree to proceed?"
"""

async def entrypoint(ctx: JobContext) -> None:
    await ctx.connect(auto_subscribe="audio_only")

    session = AgentSession(
        stt=groq.STT(model="whisper-large-v3-turbo", language="en"),
        llm=groq.LLM(model="llama-3.3-70b-versatile"),
        tts=lk_openai.TTS(
            model="kokoro",
            voice="af_alloy",
            api_key="not-needed",
            base_url="http://kokoro:8880/v1",
        ),
    )

    await session.start(
        room=ctx.room,
        agent=Agent(
            instructions=SYSTEM_PROMPT,
            tools=get_tools(ctx),
        ),
    )

if __name__ == "__main__":
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint))
```

### `tools.py` — TerraCase tool functions
```python
import httpx
from livekit.agents import function_tool, JobContext
from app_client import get_service_token, TERRACASE_API_URL

@function_tool
async def get_complaint_status(complaint_reference: str, otp: str) -> dict:
    """Get the status of a complaint after verifying caller identity with OTP."""
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            f"{TERRACASE_API_URL}/api/v1/voice/public-status",
            params={"reference": complaint_reference, "otp": otp},
            headers={"Authorization": f"Bearer {get_service_token()}"},
            timeout=10,
        )
    if resp.status_code == 403:
        return {"error": "OTP verification failed. Please check the code and try again."}
    if not resp.is_success:
        return {"error": "Could not retrieve complaint status at this time."}
    return resp.json()

@function_tool
async def record_information_response(complaint_reference: str, response_text: str) -> dict:
    """Record a verbal information response from the complainant."""
    ...

@function_tool
async def request_human_transfer() -> dict:
    """Request transfer to a human registry officer."""
    return {"action": "transfer", "message": "Connecting you to a registry officer."}

@function_tool
async def end_call(reason: str = "caller_ended") -> dict:
    """End the voice call."""
    return {"action": "end", "reason": reason}
```

**Done when:** `python agent.py dev` connects to the local LiveKit server; a browser call gets the consent disclosure, and after saying "yes" can hear a TTS response.

---

## V5 — Service-to-service auth for tools

### Changes
**`apps/api/app/core/security.py`** — `create_service_token()` and `verify_service_token()` (described in V3).

**`apps/api/app/api/routes/voice.py`** — add `get_service_user` dependency:
```python
async def get_service_user(request: Request) -> dict:
    """Accept a service JWT in Authorization: Bearer and validate scope."""
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "Service token required")
    try:
        payload = jwt.decode(auth.split()[1], settings.voice_service_secret, ...)
        if payload.get("sub") != "voice-service":
            raise HTTPException(403, "Invalid service token")
        return payload
    except JWTError:
        raise HTTPException(401, "Invalid or expired service token")
```

Protect public-status endpoint + tool endpoints with this dependency instead of `get_current_user`.

**`apps/voice-agent/app_client.py`** — mints service tokens on startup and refreshes when < 5 min remain.

**Done when:** Agent tool calls succeed with the service JWT; using the service JWT on a user endpoint (e.g. `/api/v1/complaints`) returns 403.

---

## V6 — Consent + OTP verification flow

### Consent (in the agent)
The consent disclosure is the first thing the agent says (see `SYSTEM_PROMPT` above). The agent waits for "yes"/"I agree" before any data step. If the caller says "no", "decline", or stays silent for 15s, the agent calls `end_call(reason="consent_declined")`.

The agent sets `consent_recorded = true` on the `VoiceCallSession` via a tool call after hearing "yes".

### OTP verification (in the API)
`GET /api/v1/voice/public-status?reference=...&otp=...`:
1. Look up the complaint by reference (complainant-safe fields only)
2. Verify the OTP against `Notification` or a dedicated `VoiceOtp` record (created when the call-link notification is sent — a 6-digit code, 15-minute TTL)
3. Return `{reference, status}` only — no internal notes, no documents

**OTP delivery in `worker.py` `voice_reminder` job:**
```python
otp = str(random.randint(100000, 999999))
# store hashed OTP in VoiceCallJob.verification_code_hash
# send in-app notification: "Your voice call verification code is: {otp}"
```

**Done when:** Agent asks for reference + OTP; wrong OTP → "verification failed" spoken; correct OTP → status spoken and recorded in `VoiceCallSession.tool_results`.

---

## V7 — Worker `voice_reminder` job → call-link notification

### Changes
**`apps/api/app/worker.py`** — add `process_voice_reminder`:
```python
async def process_voice_reminder(job_id: UUID) -> None:
    # 1. Load VoiceCallJob
    # 2. Check business hours (EAT / Africa/Nairobi, weekdays 09:00–17:00)
    # 3. Generate 6-digit OTP, hash it, store on job.verification_code_hash
    # 4. Build the call link: {WEB_BASE_URL}/voice/{session_id}
    # 5. Send in-app notification (+ email if EMAIL_PROVIDER=smtp):
    #    "Your complaint {ref} requires a response. Join the voice call: {link}
    #     Your verification code is: {otp} (valid 15 minutes)"
    # 6. Update job.status = "link_delivered"
```

**`apps/api/app/api/routes/registry.py`** — after creating `ComplaintInformationRequest`, if the complainant's `preferred_communication` is "voice":
```python
db.add(BackgroundJob(
    task_type="voice_reminder",
    entity_type="voice_call_job",
    entity_id=str(voice_job.id),
    idempotency_key=f"voice:{voice_job.id}:reminder",
))
```

Same pattern in `apps/api/app/api/routes/adr.py` after `schedule_session`.

**Done when:** Creating an information request triggers a notification containing a working `/voice/{sessionId}` link with an OTP.

---

## V8 — Audit trail

### Changes
**`apps/api/app/services/voice.py`** — in `VoiceOrchestrator.dispatch` (session start) and when session ends:
```python
# on session start
db.add(AuditLog(
    actor_id=requested_by_id,
    action="voice_call_started",
    resource_type="voice_call_session",
    resource_id=str(session.id),
))

# on session end (in execute_tool → END_CALL)
session.ended_at = datetime.now(timezone.utc)
duration = int((session.ended_at - session.started_at).total_seconds())
session.duration_seconds = duration
db.add(AuditLog(
    actor_id=requested_by_id,
    action="voice_call_completed",
    resource_type="voice_call_session",
    resource_id=str(session.id),
    metadata={"outcome": session.outcome, "duration_seconds": duration},
))
```

Verify `VoiceCallSession` has `duration_seconds`, `transcript` (JSON list of turn texts), `caller_phone_hash` (SHA-256 of the phone number, populated when PSTN is used in Tier 3).

**Done when:** After a completed browser call, two `AuditLog` rows exist; `duration_seconds` is non-null; transcript captures the tool_results.

---

## V9 — Public-status endpoint (also needed for V6)

**`GET /api/v1/voice/public-status`** — no session auth, rate-limited (10 req/min per IP via Redis rate limiter), returns only `{reference, status}`.

```python
@router.get("/public-status")
@rate_limited(limit=10, window=60)
async def public_voice_status(reference: str, otp: str, db: Db):
    job = await db.scalar(select(VoiceCallJob).where(VoiceCallJob.reference == reference))
    if not job:
        raise HTTPException(404, "Reference not found")
    # Verify OTP
    supplied_hash = hashlib.sha256(otp.encode()).hexdigest()
    if not hmac.compare_digest(job.verification_code_hash or "", supplied_hash):
        raise HTTPException(403, "Verification failed")
    # Return public-safe status only
    complaint = await db.scalar(select(Complaint).where(Complaint.reference == reference))
    return {"reference": reference, "status": complaint.status.value if complaint else "unknown"}
```

---

## V10 — Kokoro-FastAPI sidecar in docker-compose

Kokoro needs a running `Kokoro-FastAPI` server. Add it to docker-compose as an optional profile `--profile kokoro`:

```yaml
kokoro:
  image: ghcr.io/remsky/kokoro-fastapi-cpu:v0.2.1   # CPU-only build, ~1GB
  profiles: [kokoro]
  ports:
    - "8880:8880"
  environment:
    KOKORO_VOICE: af_alloy
```

The agent uses `edge-tts` fallback when Kokoro is unreachable (graceful degradation in `tts.py`).

---

## Kokoro-FastAPI vs edge-tts fallback

The agent needs to work even without Kokoro running. Add a `FallbackTTS` wrapper that tries Kokoro first and falls back to `edge-tts`:

```python
# in agent.py — TTS selection
kokoro_base = os.getenv("KOKORO_BASE_URL", "http://kokoro:8880/v1")
try:
    tts = lk_openai.TTS(model="kokoro", voice="af_alloy", api_key="not-needed", base_url=kokoro_base)
except Exception:
    # Kokoro not available — use edge-tts server or openai-compatible fallback
    tts = lk_openai.TTS(...)   # edge-tts wrapped behind OpenAI TTS compat endpoint
```

For the initial implementation, `edge-tts` runs as a lightweight server using [`edgetts-server`](https://pypi.org/project/edgetts-server/) or the agent calls it directly via subprocess. The simplest path: include `edge-tts` in the agent's `requirements.txt` and use it via `asyncio.subprocess` to synthesize audio when Kokoro is unavailable.

---

## Wave V — Execution Order

```
V1 (un-sandbox voice) ─────────────────────────────► enables all real-mode tests
V2 (LiveKit in compose) ────────────────────────────► enables V3 token minting
V3 (token endpoint + join page) ──► V4 (agent) ──────► V6 (consent + OTP)
V5 (service auth) ───────────────────► V4 tools
V7 (worker reminder) ────────────────────────────────► closes the notification loop
V8 (audit trail) ───────────────────────────────────► compliance
V9 (public-status endpoint) ─────────────────────────► V6 OTP verification
V10 (Kokoro sidecar) ────────────────────────────────► optional, fallback works without it
```

---

## Checklist

- [x] V1 Un-sandbox voice service (`VOICE_REAL_MODE` config gate + migration 0015 drops is_synthetic constraint)
- [x] V2 LiveKit server in docker-compose + `livekit.yaml`
- [x] V3 Room-token endpoint (`POST /api/v1/voice/rooms`) + `/voice/[sessionId]` join page
- [x] V4 Voice agent service (`apps/voice-agent/`: agent.py, tools.py, app_client.py, Dockerfile)
- [x] V5 Service-to-service JWT (`create_service_token`/`verify_service_token`, `/service-token` endpoint)
- [x] V6 OTP generation (`generate_voice_otp`) wired into V7 worker job
- [x] V7 Worker `voice_reminder` job → call-link + OTP in-app notification; registry + ADR emit it
- [x] V8 Audit trail (`voice_call_started`/`voice_call_completed` AuditLog in `VoiceOrchestrator.dispatch` and END_CALL)
- [x] V9 Public-status endpoint (`GET /api/v1/voice/public-status`, OTP-gated)
- [x] V10 Kokoro-FastAPI sidecar in docker-compose (profile-gated `--profile kokoro`)

---

## Files to Create / Modify

| File | Action |
|---|---|
| `apps/api/app/core/config.py` | Add `voice_real_mode`, `voice_service_secret`, `livekit_url/key/secret` |
| `apps/api/app/core/security.py` | Add `create_service_token`, `verify_service_token` |
| `apps/api/app/services/voice.py` | Modify `check_call_eligibility` for `VOICE_REAL_MODE` |
| `apps/api/app/api/routes/voice.py` | Add `POST /rooms`, `GET /public-status`, service auth dependency |
| `apps/api/app/worker.py` | Add `process_voice_reminder` job type |
| `apps/api/app/api/routes/registry.py` | Enqueue `voice_reminder` on information request |
| `apps/api/app/api/routes/adr.py` | Enqueue `voice_reminder` on session scheduling |
| `apps/api/requirements.txt` | Add `livekit-api>=0.7,<1` |
| `apps/voice-agent/agent.py` | New — LiveKit agent entrypoint |
| `apps/voice-agent/tools.py` | New — TerraCase tool functions |
| `apps/voice-agent/app_client.py` | New — service token + API client |
| `apps/voice-agent/Dockerfile` | New |
| `apps/voice-agent/requirements.txt` | New |
| `apps/voice-agent/livekit.yaml` | New — LiveKit server config |
| `apps/web/src/app/voice/[sessionId]/page.tsx` | New — join page |
| `apps/web/package.json` | Add `@livekit/components-react`, `livekit-client` |
| `docker-compose.yml` | Add `livekit`, `kokoro` (profile-gated) services |
| `.env` / `apps/api/.env` | Add `LIVEKIT_*`, `VOICE_*` vars |
| `apps/api/tests/test_voice_real_mode.py` | New — real-mode eligibility + token tests |
| `apps/api/tests/test_voice_service_auth.py` | New — service JWT tests |
