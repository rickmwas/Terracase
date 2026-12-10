# TerraCase — Sprint Plan: Tracks 1–4 to Completion

**Goal:** Ship everything in Tracks 1–4 in one focused sprint, leaving only Track 5 (RAG) and Track 6 (Voice Agent) for the next sprint.

**Current state:**
- Track 1: 6/8 done. Remaining: T1-4 (S3 storage) and T1-5 (malware scanning).
- Track 2: 0/5 done.
- Track 3: 0/6 done.
- Track 4: 0/4 done.

**Total remaining tasks: 17**

---

## Execution Order

The tasks below are ordered so each one can be picked up without waiting on anything else except where explicitly noted. Everything in the same "wave" can be worked in parallel.

```
Wave A  (start immediately)
  T1-4  S3 storage adapter
  T1-5  Malware scanning

Wave B  (start after Wave A passes tests)
  T2-1  Worker as a Docker service
  T2-2  PDF / OCR extraction  ← already done in documents.py, just needs wiring
  T2-3  Cross-platform TTS (edge_tts)
  T2-4  Notification delivery end-to-end
  T2-5  Add web + worker to docker-compose

Wave C  (start in parallel with Wave B)
  T3-1  ADR read/list endpoints
  T3-2  Complainant portal endpoints
  T3-3  Investigator findings and interview records
  T3-4  Fix reports financial aggregation
  T3-5  OpenAPI BearerAuth security scheme
  T3-6  Frontend: wire missing portal pages  ← depends on T3-1 through T3-5

Wave D  (start after Wave B and Wave C pass tests)
  T4-1  Run test suite against PostgreSQL
  T4-2  GitHub Actions CI pipeline
  T4-3  Playwright E2E tests
  T4-4  Branch protection (manual step)
```

---

## Wave A — Finish Track 1

### T1-4 — S3-compatible storage adapter

**Files to touch:**
- `apps/api/app/services/storage.py` — add `S3DocumentStorage` class
- `apps/api/app/core/config.py` — add S3 settings
- `apps/api/requirements.txt` — add `boto3`
- `apps/api/tests/test_s3_storage.py` — new test file

**What to build:**

`storage.py` already has `LocalDocumentStorage`. Add `S3DocumentStorage` with the same `save(complaint_id, original_name, content) -> (path, key)` and `read(storage_key) -> bytes` interface. The `read` method generates a presigned GET URL and fetches it, keeping the interface synchronous for now (the worker calls it in `asyncio.to_thread`).

Add a factory function `get_document_storage() -> LocalDocumentStorage | S3DocumentStorage` that reads `STORAGE_PROVIDER` from settings and returns the right backend. Replace every direct `LocalDocumentStorage()` construction in `complaints.py`, `cases.py`, `investigations.py`, and `worker.py` with a call to `get_document_storage()`.

New settings in `config.py`:
```python
storage_provider: str = "local"          # "local" | "s3"
s3_bucket: str | None = None
s3_endpoint_url: str | None = None       # MinIO endpoint or AWS region URL
s3_access_key_id: str | None = None
s3_secret_access_key: str | None = None
s3_region: str = "us-east-1"
s3_presign_expiry_seconds: int = 3600
```

Production startup validator: if `APP_ENV=production` and `STORAGE_PROVIDER=s3`, raise if `s3_bucket` or `s3_access_key_id` are unset.

`S3DocumentStorage.save` uploads bytes to `{bucket}/{complaint_id}/{uuid}-{filename}` using `put_object`. Returns `(s3://bucket/key, key)`.

`S3DocumentStorage.read` calls `get_object` and returns the body bytes directly (no presigned URL needed for internal server reads; presigned URLs are only needed if we ever serve files directly to browsers, which is a future step).

**Tests:**
- Unit tests mocking `boto3.client` — verify correct bucket, key structure, and content
- Verify `STORAGE_PROVIDER=local` returns `LocalDocumentStorage`
- Verify `STORAGE_PROVIDER=s3` returns `S3DocumentStorage`
- Verify production validator rejects `STORAGE_PROVIDER=s3` without bucket configured

**Done when:** `get_document_storage()` returns the right backend based on config; existing local storage tests still pass; S3 unit tests pass with mocked boto3.

---

### T1-5 — Malware scanning integration

**Files to touch:**
- `apps/api/app/services/documents.py` — add `scan_document()` and `MalwareScanResult`
- `apps/api/app/core/config.py` — add `malware_scanner`, `clamav_socket` settings
- `apps/api/app/api/routes/complaints.py` — call scanner before saving document
- `apps/api/requirements.txt` — add `pyclamd`
- `apps/api/tests/test_malware_scan.py` — new test file
- `docker-compose.yml` — add `clamav` service

**What to build:**

Add to `documents.py`:
```python
class MalwareScanResult(str, Enum):
    CLEAN    = "clean"
    INFECTED = "infected"
    ERROR    = "error"       # scanner unavailable — treat as blocked

def scan_document(content: bytes) -> MalwareScanResult:
    ...
```

Logic inside `scan_document`:
- If `MALWARE_SCANNER=none` → return `MalwareScanResult.CLEAN` immediately (dev mode)
- If `MALWARE_SCANNER=clamav`:
  - Connect to ClamAV via Unix socket (`CLAMAV_SOCKET`, default `/var/run/clamav/clamd.ctl`) or TCP (`CLAMAV_HOST:CLAMAV_PORT`)
  - Scan bytes with `pyclamd` — if `FOUND` → `INFECTED`, if `OK` → `CLEAN`, on exception → `ERROR`

Call `scan_document` in the complaints upload endpoint (`complaints.py`) **before** calling `storage.save()`. Set `document.malware_scan_status` to the result. If `INFECTED` or `ERROR` (when `MALWARE_SCANNER=clamav`), return HTTP 422 and do not save the file.

Also add a `clamav` service to `docker-compose.yml` using `clamav/clamav:stable` so the full stack can test it locally. Gate it behind a compose profile `--profile clamav` so it doesn't start by default in dev.

New settings:
```python
malware_scanner: str = "none"         # "none" | "clamav"
clamav_socket: str | None = None      # e.g. "/var/run/clamav/clamd.ctl"
clamav_host: str = "clamav"
clamav_port: int = 3310
```

**Tests:**
- `scan_document` returns `CLEAN` when `MALWARE_SCANNER=none`
- Mock `pyclamd` to return FOUND — verify upload returns 422
- Mock `pyclamd` to return OK — verify upload returns 201
- EICAR test string with real ClamAV (skipped unless `MALWARE_SCANNER=clamav` env is set)

**Done when:** Upload with `MALWARE_SCANNER=none` sets `malware_scan_status = "clean"` and succeeds; with `MALWARE_SCANNER=clamav` and mocked infected result returns 422.

---

## Wave B — Track 2: Worker & Integrations

### T2-1 — Worker as a persistent Docker service

**Files to touch:**
- `docker-compose.yml` — add `worker` service
- `apps/api/Dockerfile` — fix Python version (currently says 3.12, project uses 3.13); add `CMD` variant for worker
- `apps/api/app/worker.py` — confirm `if __name__ == "__main__"` entry point works

**What to build:**

The worker already has a `run_worker()` async loop and `if __name__ == "__main__": asyncio.run(run_worker())`. It just needs to be a service.

In `docker-compose.yml` add:
```yaml
worker:
  build:
    context: ./apps/api
  command: python -m app.worker
  environment:
    DATABASE_URL: postgresql+asyncpg://terracase:terracase@postgres:5432/terracase
    REDIS_URL: redis://redis:6379/0
    JWT_SECRET_KEY: ${JWT_SECRET_KEY:?...}
    APP_ENV: ${APP_ENV:-development}
    STORAGE_PROVIDER: ${STORAGE_PROVIDER:-local}
  depends_on:
    postgres:
      condition: service_healthy
    redis:
      condition: service_started
  restart: unless-stopped
```

Fix `Dockerfile`: change `FROM python:3.12-slim` to `FROM python:3.13-slim`. Add a non-root user (`RUN adduser --disabled-password --gecos "" appuser && chown -R appuser /app`).

**Done when:** `docker compose up worker` starts cleanly; a row manually inserted into `background_jobs` with `status=queued` and `task_type=email_notification` gets picked up within 10 seconds (observable in worker logs).

---

### T2-2 — PDF and OCR extraction wiring

**Status note:** `documents.py` already implements full PDF text extraction (`pymupdf`) and scanned-image OCR (`pytesseract`) in `extract_document_with_provenance`. This task verifies the worker actually reaches this code and the results are stored correctly.

**Files to touch:**
- `apps/api/app/worker.py` — verify `process_document` calls `extract_document_with_provenance` and stores `extraction_method` / `page_count`
- `apps/api/tests/test_worker.py` — add PDF extraction test

**What to build:**

Read `process_document` in `worker.py`. It already calls `extract_document_with_provenance(storage, storage_key, content_type)` and stores the result. The gap is that it sets `document.sha256` and `document.page_count` from the result, but confirm those fields exist in the model and are being saved.

Add a worker test that:
1. Creates a minimal valid PDF in memory (using `pymupdf`)
2. Saves it to local storage
3. Creates a `Document` row and a `BackgroundJob` row
4. Calls `process_document(document_id)` directly
5. Asserts `document.extraction_status == "completed"` and `document.extraction_method == "pymupdf_text"`

**Done when:** Worker test passes; `extraction_method`, `page_count`, and `sha256` are populated after processing.

---

### T2-3 — Cross-platform TTS with edge_tts

**Files to touch:**
- `apps/api/app/worker.py` — replace SAPI5-only path with provider switch
- `apps/api/app/core/config.py` — add `tts_provider: str = "none"` (already exists, extend values)
- `apps/api/requirements.txt` — add `edge-tts`
- `apps/api/tests/test_worker.py` — add TTS provider test

**What to build:**

Replace the `process_audio_briefing` function's `if os.name != "nt": raise RuntimeError` block with a provider dispatch:

```python
async def process_audio_briefing(briefing_id: UUID) -> None:
    provider = settings.tts_provider.strip().lower()
    if provider == "none":
        raise RuntimeError("TTS_PROVIDER is not configured.")
    if provider in {"sapi", "pyttsx3", "sapi5"}:
        await _tts_sapi(briefing_content, output_path)
    elif provider == "edge_tts":
        await _tts_edge(briefing_content, output_path)
    else:
        raise RuntimeError(f"Unknown TTS provider: {provider}")
```

`_tts_edge` uses `edge_tts.Communicate(text, voice="en-US-JennyNeural").save(str(output_path))`. It is async-native so no `asyncio.to_thread` needed.

Add `edge-tts>=6.1,<7` to `requirements.txt`.

**Done when:** With `TTS_PROVIDER=edge_tts`, a `tts_briefing` job produces a valid audio file; `TTS_PROVIDER=sapi5` still works on Windows; `TTS_PROVIDER=none` raises a clear error.

---

### T2-4 — Notification email delivery end-to-end

**Files to touch:**
- `apps/api/app/worker.py` — verify `process_email_notification` path is complete
- `apps/api/tests/test_worker.py` — add notification delivery test with mock SMTP

**What to build:**

`process_email_notification` already exists in `worker.py` and calls `get_email_provider(settings).send(address, subject, body)`. Verify the full path:

1. A `Notification` row with `channel="email"` and `delivery_status="pending"` exists
2. A `BackgroundJob` with `task_type="email_notification"` and `entity_id=str(notification.id)` is queued
3. Worker picks it up, calls `process_email_notification(notification_id)`
4. `delivery_status` is set to `"delivered"` on success, `"failed"` after max retries

Add a test that mocks `SMTPEmailProvider.send` to succeed, then to fail, checking retry behaviour.

**Done when:** Worker test shows `delivery_status = "delivered"` on mock success; `delivery_status = "failed"` after `MAX_JOB_ATTEMPTS` mock failures.

---

### T2-5 — Add `web` and `worker` services to docker-compose

**Files to touch:**
- `docker-compose.yml` — add `web` service
- `apps/web/Dockerfile` — create

**What to build:**

`apps/web/Dockerfile`:
```dockerfile
FROM node:22-alpine AS builder
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM node:22-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
RUN addgroup -S appgroup && adduser -S appuser -G appgroup
COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static
COPY --from=builder /app/public ./public
USER appuser
EXPOSE 3000
CMD ["node", "server.js"]
```

Requires `output: "standalone"` in `next.config.js` (add it if missing).

Add to `docker-compose.yml`:
```yaml
web:
  build:
    context: ./apps/web
  environment:
    NEXT_PUBLIC_API_URL: http://api:8000
  ports:
    - "3000:3000"
  depends_on:
    - api
```

**Done when:** `docker compose up web` builds and serves the Next.js app; `curl http://localhost:3000` returns 200.

---

## Wave C — Track 3: Missing API Surface & Frontend

### T3-1 — ADR read/list endpoints

**Status note:** `GET /api/v1/adr/referrals`, `GET /api/v1/adr/referrals/{id}`, `GET /api/v1/adr/referrals/{id}/sessions`, and `GET /api/v1/adr/referrals/{id}/agreements` **already exist** in `adr.py` (added in a previous migration). Verify they work and are correctly scoped.

**Files to touch:**
- `apps/api/app/api/routes/adr.py` — verify existing endpoints, add any missing scoping
- `apps/api/tests/test_workflow_routes.py` — add ADR list endpoint tests

**What to build:**

Read the existing `list_referrals` and `list_sessions`/`list_agreements` endpoints. Confirm:
- ADR officer only sees their own referrals ✓ (already filtered)
- Complainant only sees referrals for their complaints ✓
- Advocate only sees referrals for cases they have access to ✓

Write tests asserting each role sees only the right subset.

**Done when:** ADR officer calling `GET /api/v1/adr/referrals` sees only their referrals; admin sees all; `403` for investigator role.

---

### T3-2 — Complainant portal endpoints

**Status note:** `GET /api/v1/complaints/{id}` already returns the complaint. `GET /api/v1/complaints/{id}/timeline` already returns status history. `GET /api/v1/complaints/{id}/documents` already exists. The gap is a **financial summary** endpoint that shows amounts owed and paid without leaking internal notes.

**Files to touch:**
- `apps/api/app/api/routes/complaints.py` — add `GET /{complaint_id}/financials`
- `apps/api/tests/test_complaints.py` — extend with financials test

**What to build:**

`GET /api/v1/complaints/{complaint_id}/financials` — only accessible to the complainant who owns the complaint. Returns:
```json
{
  "obligations": [
    {"obligation_type": "settlement", "amount": "10000.00", "currency": "KES",
     "paid": "5000.00", "remaining": "5000.00", "status": "active"}
  ],
  "total_owed": "10000.00",
  "total_paid": "5000.00",
  "currency": "KES"
}
```

Fetches `FinancialObligation` rows linked to the complaint's case. Does NOT expose `FinancialTransaction` detail, investigator notes, or internal flags.

**Done when:** Complainant calling `GET /complaints/{id}/financials` returns their own obligation summary; another complainant's ID returns 403.

---

### T3-3 — Investigator findings and interview records

**Files to touch:**
- `apps/api/app/api/routes/investigations.py` — add findings and interview endpoints
- `apps/api/app/models/models.py` — verify `InvestigationFinding` and `InterviewRecord` models exist; add if not
- Alembic migration if models are new
- `apps/api/tests/test_workflow_routes.py` — add findings tests

**What to build:**

Check `models.py` for `InvestigationFinding` and `InterviewRecord`. If they don't exist, add minimal models and a migration.

Add to `investigations.py`:
- `POST /cases/{case_id}/investigation/findings` — create a finding (conclusion, recommendation, severity)
- `GET /cases/{case_id}/investigation/findings` — list findings for the case
- `POST /cases/{case_id}/investigation/interviews` — record an interview (interviewee name, date, summary)
- `GET /cases/{case_id}/investigation/interviews` — list interviews

All gated by `require_case_access` + `require_investigator`.

**Done when:** Investigator assigned to Case A can POST and GET findings; investigator not assigned to Case A gets 403.

---

### T3-4 — Fix reports financial aggregation

**Files to touch:**
- `apps/api/app/api/routes/reports.py` — fix `overview` financial section
- `apps/api/tests/test_workflow_routes.py` — add report aggregation test

**What to build:**

The current `overview` endpoint groups `FinancialTransaction` by `currency + status` and sums raw amounts. It does not net out refunds.

Replace the financial section with:
```python
from sqlalchemy import case as sql_case, func

net_expr = sql_case(
    (FinancialTransaction.transaction_type == "payment", FinancialTransaction.amount),
    (FinancialTransaction.transaction_type == "refund", -FinancialTransaction.amount),
    else_=Decimal("0"),
)
money = await db.execute(
    select(
        FinancialTransaction.currency,
        func.sum(net_expr).label("net_collected"),
        func.sum(
            sql_case((FinancialTransaction.transaction_type == "payment", FinancialTransaction.amount), else_=Decimal("0"))
        ).label("gross_payments"),
        func.sum(
            sql_case((FinancialTransaction.transaction_type == "refund", FinancialTransaction.amount), else_=Decimal("0"))
        ).label("total_refunds"),
    )
    .where(FinancialTransaction.status == "reconciled")
    .group_by(FinancialTransaction.currency)
)
```

Return `net_collected`, `gross_payments`, `total_refunds` per currency.

**Done when:** A case with a KES 10,000 payment and KES 2,000 refund shows `net_collected: 8000.00`.

---

### T3-5 — OpenAPI BearerAuth security scheme

**Files to touch:**
- `apps/api/app/main.py` — add `openapi_extra` and `SecurityScheme`

**What to build:**

FastAPI supports adding a global security scheme via the `openapi()` override or via `SecurityBase` dependencies. The cleanest approach is:

```python
from fastapi.security import HTTPBearer

# in main.py
security = HTTPBearer(auto_error=False)

app = FastAPI(
    ...
    openapi_tags=[...],
)
```

Then patch the generated OpenAPI schema on first call to inject `BearerAuth`:

```python
from fastapi.openapi.utils import get_openapi

def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=..., version=..., routes=app.routes)
    schema.setdefault("components", {}).setdefault("securitySchemes", {})["BearerAuth"] = {
        "type": "http", "scheme": "bearer", "bearerFormat": "JWT"
    }
    for path in schema.get("paths", {}).values():
        for operation in path.values():
            if isinstance(operation, dict):
                operation.setdefault("security", [{"BearerAuth": []}])
    app.openapi_schema = schema
    return schema

app.openapi = custom_openapi
```

**Done when:** `GET /openapi.json` contains `"BearerAuth"` under `components.securitySchemes`; `/docs` Swagger UI shows the Authorize button.

---

### T3-6 — Frontend: wire missing portal pages

**Files to touch:**
- `apps/web/src/app/adr/referrals/[id]/page.tsx` — load sessions and agreements
- `apps/web/src/app/complainant/complaints/[id]/page.tsx` — add financial summary tab
- `apps/web/src/app/investigator/cases/[id]/page.tsx` — add findings panel
- `apps/web/src/lib/api.ts` — add new API calls

**What to build:**

This task depends on T3-1 through T3-5. For each page:

**ADR referral detail** (`adr/referrals/[id]/page.tsx`):
- Call `GET /api/v1/adr/referrals/{id}/sessions` and render a sessions table
- Call `GET /api/v1/adr/referrals/{id}/agreements` and render agreements with consent status
- Empty state: "No sessions scheduled yet" / "No agreement proposed yet"

**Complainant complaint detail** (`complainant/complaints/[id]/page.tsx`):
- Add a "Financials" tab calling `GET /api/v1/complaints/{id}/financials`
- Show obligations table: amount, paid, remaining
- Empty state: "No financial obligations yet"

**Investigator case detail** (`investigator/cases/[id]/page.tsx`):
- Add "Findings" panel with a form to submit a finding and a list of existing ones
- Call `POST` / `GET /api/v1/cases/{id}/investigation/findings`

Each page must have proper loading state, error boundary, and empty state — no infinite spinners.

**Done when:** Each page renders real data from the API without console errors; empty states show human-readable messages.

---

## Wave D — Track 4: Testing & CI/CD

### T4-1 — Run test suite against PostgreSQL

**Files to touch:**
- `apps/api/tests/conftest.py` — add Postgres fixture controlled by `TEST_DATABASE_URL`
- `apps/api/pytest.ini` — add marker for `postgres` tests

**What to build:**

Add a second fixture `pg_session` that uses `TEST_DATABASE_URL` when it starts with `postgresql+asyncpg://`. When the env var points to SQLite (default), `pg_session` is skipped automatically.

The Postgres fixture must run `alembic upgrade head` before creating the session, since the vector/enum types need Alembic migrations, not `create_all`.

Tag all existing `db_session`-based tests to also run with `pg_session` using `pytest.mark.parametrize` or a conftest fixture alias. Tests that use `pg_session` are marked `@pytest.mark.postgres` and skipped unless `TEST_DATABASE_URL` is a Postgres DSN.

**Done when:** `TEST_DATABASE_URL=postgresql+asyncpg://terracase:terracase@localhost:5432/terracase_test pytest -m postgres -q` passes all tests with zero SQLite workarounds; UUID/enum issues that only appear on Postgres are caught.

---

### T4-2 — GitHub Actions CI pipeline

**Files to touch:**
- `.github/workflows/ci.yml` — create

**What to build:**

```yaml
name: CI
on:
  push:
    branches: [main]
  pull_request:

jobs:
  backend:
    runs-on: ubuntu-latest
    services:
      postgres:
        image: pgvector/pgvector:pg16
        env:
          POSTGRES_DB: terracase_test
          POSTGRES_USER: terracase
          POSTGRES_PASSWORD: terracase
        options: >-
          --health-cmd pg_isready
          --health-interval 5s
          --health-retries 10
      redis:
        image: redis:7-alpine
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with: { python-version: "3.13" }
      - run: pip install -r requirements.txt
        working-directory: apps/api
      - run: alembic check
        working-directory: apps/api
        env:
          DATABASE_URL: postgresql+asyncpg://terracase:terracase@localhost:5432/terracase_test
      - run: pytest -q
        working-directory: apps/api
        env:
          TEST_DATABASE_URL: postgresql+asyncpg://terracase:terracase@localhost:5432/terracase_test

  frontend:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with: { node-version: "22" }
      - run: npm ci
        working-directory: apps/web
      - run: npm run lint
        working-directory: apps/web
      - run: npm run typecheck
        working-directory: apps/web
      - run: npm test
        working-directory: apps/web
      - run: npm run build
        working-directory: apps/web
```

**Done when:** A PR with a failing test blocks merge; green PRs show both `backend` and `frontend` checks passing.

---

### T4-3 — Playwright E2E tests

**Files to touch:**
- `apps/web/playwright.config.ts` — create
- `apps/web/e2e/lifecycle.spec.ts` — create
- `apps/web/package.json` — add `@playwright/test` dev dependency and `e2e` script

**What to build:**

The E2E test spins up against a local stack seeded by `seed_demo.py`. It covers the core lifecycle in one scenario:

```
1. Register as complainant → submit complaint
2. Login as registry officer → review complaint → register case
3. Login as registry officer → assign case to investigator
4. Login as investigator → add note → generate briefing
5. Login as ADR officer → create referral → schedule session
6. Login as complainant → check status shows "ADR"
7. Login as finance officer → record a payment → check obligation balance
```

Use `@playwright/test` fixtures for login state so each role reuses a saved session cookie.

Add to CI as a separate optional job (`continue-on-error: true` initially) that runs only on the `main` branch against the Docker Compose stack.

**Done when:** `npx playwright test` passes the lifecycle scenario end-to-end against a locally running stack; the test is non-flaky across 3 consecutive runs.

---

### T4-4 — Branch protection (manual step)

**Files to touch:**
- `CONTRIBUTING.md` — document the rules

**What to configure in GitHub:**
1. Settings → Branches → Add rule for `main`
2. Require status checks: `backend`, `frontend`
3. Require at least 1 approving review
4. Disallow force pushes
5. Require branches to be up to date before merging

**Done when:** A test PR cannot be merged without both CI jobs green and one approval; `CONTRIBUTING.md` documents these rules.

---

## Dependency Map

```
T1-4 ──────────────────────────────────────────────────► T2-1
T1-5 ──────────────────────────────────────────────────► T2-1
                                                         T2-1 ──► T2-2
                                                         T2-1 ──► T2-3
                                                         T2-1 ──► T2-4
                                                         T2-5 (independent, just needs T2-1 done)

T3-1 ─────────┐
T3-2 ─────────┤
T3-3 ─────────┼──► T3-6 (frontend wiring)
T3-4 ─────────┤
T3-5 ─────────┘

T2-1..T2-5 + T3-1..T3-5 ──► T4-1 (run tests against PG)
T4-1 ──────────────────────► T4-2 (CI pipeline)
T4-2 ──────────────────────► T4-3 (E2E, runs in CI)
T4-2 ──────────────────────► T4-4 (branch protection, requires CI to exist)
```

---

## Files Created or Modified Per Wave

### Wave A
| File | Action |
|---|---|
| `apps/api/app/services/storage.py` | Add `S3DocumentStorage`, `get_document_storage()` |
| `apps/api/app/core/config.py` | Add S3 + malware scanner settings |
| `apps/api/app/services/documents.py` | Add `scan_document()`, `MalwareScanResult` |
| `apps/api/app/api/routes/complaints.py` | Call `get_document_storage()`, call `scan_document()` |
| `apps/api/app/api/routes/cases.py` | Call `get_document_storage()` |
| `apps/api/app/api/routes/investigations.py` | Call `get_document_storage()` |
| `apps/api/app/worker.py` | Call `get_document_storage()` |
| `apps/api/requirements.txt` | Add `boto3`, `pyclamd` |
| `docker-compose.yml` | Add `clamav` service (profile-gated) |
| `apps/api/tests/test_s3_storage.py` | New |
| `apps/api/tests/test_malware_scan.py` | New |

### Wave B
| File | Action |
|---|---|
| `docker-compose.yml` | Add `worker` service, add `web` service |
| `apps/api/Dockerfile` | Fix Python 3.12 → 3.13, add non-root user |
| `apps/web/Dockerfile` | Create multi-stage Next.js build |
| `apps/api/app/worker.py` | Add edge_tts provider, fix TTS dispatch |
| `apps/api/requirements.txt` | Add `edge-tts` |
| `apps/api/tests/test_worker.py` | Add PDF extraction + TTS + notification tests |

### Wave C
| File | Action |
|---|---|
| `apps/api/app/api/routes/adr.py` | Verify/test existing list endpoints |
| `apps/api/app/api/routes/complaints.py` | Add `GET /{id}/financials` |
| `apps/api/app/api/routes/investigations.py` | Add findings + interview endpoints |
| `apps/api/app/api/routes/reports.py` | Fix financial aggregation |
| `apps/api/app/main.py` | Add OpenAPI BearerAuth scheme |
| `apps/api/app/models/models.py` | Add `InvestigationFinding`, `InterviewRecord` if missing |
| `apps/api/migrations/versions/` | New migration if models added |
| `apps/web/src/app/adr/referrals/[id]/page.tsx` | Wire sessions + agreements |
| `apps/web/src/app/complainant/complaints/[id]/page.tsx` | Add financials tab |
| `apps/web/src/app/investigator/cases/[id]/page.tsx` | Add findings panel |
| `apps/web/src/lib/api.ts` | Add new API calls |

### Wave D
| File | Action |
|---|---|
| `apps/api/tests/conftest.py` | Add Postgres fixture |
| `.github/workflows/ci.yml` | Create |
| `apps/web/e2e/lifecycle.spec.ts` | Create |
| `apps/web/playwright.config.ts` | Create |
| `apps/web/package.json` | Add Playwright dev dep |
| `CONTRIBUTING.md` | Document branch protection rules |

---

## Checklist

### Wave A — Finish Track 1
- [x] T1-4 S3 storage adapter + `get_document_storage()` factory
- [x] T1-5 Malware scanning integration

### Wave B — Track 2
- [x] T2-1 Worker as a Docker service (Dockerfile fix + docker-compose)
- [x] T2-2 PDF extraction wiring verified with worker test
- [x] T2-3 Cross-platform TTS with edge_tts
- [x] T2-4 Notification email delivery end-to-end worker test
- [x] T2-5 `web` and `worker` services in docker-compose

### Wave C — Track 3
- [x] T3-1 ADR list endpoints verified + tested
- [x] T3-2 Complainant financials endpoint
- [x] T3-3 Investigator findings + interview endpoints
- [x] T3-4 Reports financial aggregation fix
- [x] T3-5 OpenAPI BearerAuth scheme
- [x] T3-6 Frontend portal pages wired

### Wave D — Track 4
- [x] T4-1 PostgreSQL test suite (infra existed; new tables added to TRUNCATE; CI runs `-m postgres`)
- [x] T4-2 GitHub Actions CI (existed; Python 3.12 → 3.13 fixed)
- [x] T4-3 Playwright E2E lifecycle test (skeleton; needs running stack to execute)
- [ ] T4-4 Branch protection (manual — requires GitHub repo settings access)
