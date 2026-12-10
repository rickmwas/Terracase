# TerraCase — Runbook

**Covers:** local development, test-production, and going live.  
**Last updated:** 2026-12-10  
**Stack:** Python 3.13 · FastAPI · Next.js 16 · PostgreSQL 16 (pgvector) · Redis 7 · LiveKit · Groq AI

---

## Table of contents

1. [Prerequisites](#1-prerequisites)
2. [Repository layout](#2-repository-layout)
3. [Running locally (development)](#3-running-locally-development)
4. [Running the full stack with Docker Compose](#4-running-the-full-stack-with-docker-compose)
5. [Running the voice agent](#5-running-the-voice-agent)
6. [Seeding the institutional corpus](#6-seeding-the-institutional-corpus)
7. [Environment variables reference](#7-environment-variables-reference)
8. [User roles and default accounts](#8-user-roles-and-default-accounts)
9. [Running the test suite](#9-running-the-test-suite)
10. [Going live — production checklist](#10-going-live--production-checklist)
11. [Infrastructure: going live on a VPS](#11-infrastructure-going-live-on-a-vps)
12. [Monitoring and operations](#12-monitoring-and-operations)
13. [Troubleshooting](#13-troubleshooting)

---

## 1. Prerequisites

### Local development
| Tool | Minimum version | Install |
|---|---|---|
| Python | 3.13 | [python.org](https://python.org) or `pyenv` |
| Node.js | 22 | [nodejs.org](https://nodejs.org) or `nvm` |
| Docker Desktop | 24+ | [docker.com](https://docker.com/products/docker-desktop) |
| Git | any | bundled on most systems |

### Going live (additional)
| Tool | Notes |
|---|---|
| A VPS or cloud VM | 2 vCPU, 4 GB RAM minimum; 4 vCPU/8 GB recommended if running Kokoro TTS |
| A domain name | For TLS / HTTPS |
| Groq API key | Free at [console.groq.com](https://console.groq.com) — no card needed |
| Africa's Talking account | For SMS/voice notifications |

---

## 2. Repository layout

```
Terracase/
├── apps/
│   ├── api/              FastAPI backend (Python)
│   │   ├── app/
│   │   │   ├── api/routes/      HTTP endpoints
│   │   │   ├── core/            config, database, security, rate limit
│   │   │   ├── models/          SQLAlchemy ORM models
│   │   │   ├── services/        business logic (voice, storage, RAG, AI, email)
│   │   │   ├── scripts/         one-off admin scripts
│   │   │   └── worker.py        background job processor
│   │   ├── migrations/   Alembic migrations (0001 → 0015)
│   │   ├── tests/        pytest suite (171 tests)
│   │   └── requirements.txt
│   ├── voice-agent/      LiveKit voice agent (Python)
│   │   ├── agent.py      entrypoint — AgentSession pipeline
│   │   ├── tools.py      TerraCase tool functions
│   │   ├── app_client.py service JWT + API client
│   │   ├── livekit.yaml  LiveKit server config
│   │   └── Dockerfile
│   └── web/              Next.js 16 frontend
│       └── src/app/      pages: admin, adr, advocate, complainant, investigator,
│                                finance, registry, reports, voice, ...
├── docs/                 Documentation (architecture, runbook, sprint plans, ...)
├── docker-compose.yml    Full stack (postgres, redis, api, worker, web, livekit, kokoro)
└── .github/workflows/ci.yml   CI pipeline
```

---

## 3. Running locally (development)

This runs each service in a terminal, connecting to Dockerized infrastructure.

### Step 1 — Start infrastructure

```bash
docker compose up -d postgres redis
```

Postgres listens on **localhost:5433**, Redis on **localhost:6380**.

> If you see `password authentication failed` on first run, another project may already be using port 5432. The compose file uses 5433 intentionally. If that is also blocked, edit the `ports` section of `docker-compose.yml`.

### Step 2 — Set up the API

```bash
cd apps/api

# Create the virtual environment
python -m venv .venv

# Activate it
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Copy the example env file
cp .env.example .env     # or create apps/api/.env manually (see section 7)
```

The API reads `apps/api/.env` automatically. The minimum `.env` for development:

```env
APP_ENV=development
DATABASE_URL=postgresql+asyncpg://terracase:terracase@localhost:5433/terracase
REDIS_URL=redis://localhost:6380/0
JWT_SECRET_KEY=dev-local-secret-change-before-production-32c
APP_CORS_ORIGINS=http://localhost:3000
AUTH_COOKIE_SECURE=false
LIVEKIT_URL=ws://localhost:7880
LIVEKIT_API_KEY=terracase
LIVEKIT_API_SECRET=dev-livekit-secret-not-for-production
VOICE_SERVICE_SECRET=dev-voice-service-secret-not-for-production
VOICE_REAL_MODE=false
WEB_BASE_URL=http://localhost:3000
```

### Step 3 — Run database migrations

```bash
# Still inside apps/api with .venv activated
alembic upgrade head
```

You should see 15 migrations applied, ending with `20261210_0015_voice_real_mode`.

### Step 4 — Bootstrap an admin account

```bash
python -m app.scripts.bootstrap_admin
```

Enter a name, email, and password when prompted. This is your first login.

### Step 5 — Seed the institutional legal corpus

```bash
python -m app.scripts.seed_institutional_corpus
```

This creates 2 `InstitutionalDocument` rows (Advocates Act excerpts, ACC procedure notes) and queues them for embedding. Start the worker next to process them.

### Step 6 — Start the background worker

```bash
# In a new terminal, inside apps/api with .venv activated
python -m app.worker
```

The worker processes background jobs: document extraction, email delivery, voice reminders, institutional corpus indexing. Leave it running while you use the app. On first run it downloads the FastEmbed model (~150 MB) — this takes a few minutes.

### Step 7 — Start the API server

```bash
# In a new terminal, inside apps/api with .venv activated
python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

API is now available at **http://localhost:8000**. Interactive docs at **http://localhost:8000/docs**.

### Step 8 — Set up and start the frontend

```bash
cd apps/web
npm install
npm run dev
```

Frontend is now available at **http://localhost:3000**.

### Step 9 — (Optional) Start LiveKit for voice calls

```bash
docker compose up -d livekit
```

LiveKit listens on **localhost:7880** (WebSocket). The voice agent (step 10) connects to it.

### Step 10 — (Optional) Start the voice agent

Requires a Groq API key. Get one free at [console.groq.com](https://console.groq.com) (no credit card).

```bash
cd apps/voice-agent

# Create a .env from the example
cp .env.example .env
# Edit .env and fill in GROQ_API_KEY

pip install -r requirements.txt

# Run in development mode (auto-reconnects)
python agent.py dev
```

The agent connects to LiveKit and waits for rooms to be created.

---

## 4. Running the full stack with Docker Compose

This builds and runs every service in containers — the closest thing to production behaviour on a laptop.

### One-time setup

Create a `.env` file in the **repo root** (next to `docker-compose.yml`):

```bash
# Generate secrets — replace these with your own
JWT_SECRET_KEY=replace-with-32-chars-or-more-random-string
LIVEKIT_API_SECRET=replace-with-your-livekit-secret
VOICE_SERVICE_SECRET=replace-with-your-voice-service-secret
GROQ_API_KEY=gsk_your_groq_key_here

# Optional
APP_ENV=development
EMAIL_PROVIDER=none
STORAGE_PROVIDER=local
MALWARE_SCANNER=none
```

### Start all services

```bash
docker compose up --build
```

This starts: **postgres**, **redis**, **api**, **worker**, **web**, **livekit**, **voice-agent**.

| Service | URL |
|---|---|
| Frontend | http://localhost:3000 |
| API | http://localhost:8000 |
| API docs | http://localhost:8000/docs |
| LiveKit | ws://localhost:7880 |
| Postgres | localhost:5433 |
| Redis | localhost:6380 |

After the first start, run migrations and seed data:

```bash
# From repo root — connect into the api container
docker compose exec api alembic upgrade head
docker compose exec api python -m app.scripts.bootstrap_admin
docker compose exec api python -m app.scripts.seed_institutional_corpus
docker compose exec worker python drain_jobs.py    # index the corpus
```

### (Optional) Start Kokoro TTS

Kokoro gives higher quality speech than the default fallback. It downloads ~1 GB on first run.

```bash
docker compose --profile kokoro up -d kokoro
```

Then set `KOKORO_BASE_URL=http://kokoro:8880/v1` in the voice-agent environment (already the default in docker-compose).

### (Optional) Start ClamAV malware scanning

```bash
docker compose --profile clamav up -d clamav
# Then set MALWARE_SCANNER=clamav in the api environment
```

---

## 5. Running the voice agent

The voice agent turns a browser tab into a real phone call with the TerraCase AI assistant.

### How a voice call works

1. A registry officer creates an **information request** for a complaint whose complainant has `preferred_communication = "voice"`.
2. The background worker generates a **6-digit OTP** and sends the complainant an in-app notification containing a link: `http://localhost:3000/voice/{sessionId}`.
3. The complainant visits the link, reads the consent screen, clicks **I agree**.
4. The browser connects to the LiveKit room. The voice agent joins automatically.
5. The agent plays the DPA consent disclosure, then asks for the complaint reference and OTP.
6. After verification, the agent reads out the complaint status and can record verbal responses.

### Triggering a test call manually

```bash
# While the API and worker are running, POST as a registry officer:
curl -s -X POST http://localhost:8000/api/v1/registry/complaints/{id}/request-information \
  -H "Authorization: Bearer <registry_token>" \
  -H "Content-Type: application/json" \
  -d '{"message": "Please clarify the incident date.", "required_items": ["Incident date"]}'
```

Then check the complainant's notifications for the voice link.

### Voice agent in VOICE_REAL_MODE

By default (`VOICE_REAL_MODE=false`) the agent only accepts synthetic `ACC-TEST-*` references. This is intentional for CI and sandbox testing.

To accept real complaint references in a real browser call:

```env
# apps/api/.env
VOICE_REAL_MODE=true
```

---

## 6. Seeding the institutional corpus

The RAG search endpoint (`GET /api/v1/cases/{id}/ai/search`) returns results from two corpora:

- **Case evidence** — uploaded documents, automatically indexed by the worker after upload.
- **Institutional corpus** — Advocates Act excerpts, ACC procedure notes. Seeded manually.

```bash
# Seed (creates InstitutionalDocument rows + queues indexing jobs)
python -m app.scripts.seed_institutional_corpus

# Then let the worker index them (or drain manually)
python drain_jobs.py
```

To add more legal references: create `.txt` files in `docs/legal-corpus/` and add entries to the `SOURCES` list in `app/scripts/seed_institutional_corpus.py`.

---

## 7. Environment variables reference

### `apps/api/.env` (all variables)

| Variable | Default | Description |
|---|---|---|
| `APP_ENV` | `development` | `development`, `test`, `production` |
| `DATABASE_URL` | `postgresql+asyncpg://...@localhost:5433/terracase` | Async Postgres connection string |
| `REDIS_URL` | `redis://localhost:6380/0` | Redis connection string |
| `JWT_SECRET_KEY` | *(must set)* | ≥32 chars, randomly generated |
| `APP_CORS_ORIGINS` | `http://localhost:3000` | Comma-separated HTTPS origins in production |
| `AUTH_COOKIE_SECURE` | `false` | `true` in production (HTTPS required) |
| `AI_PROVIDER` | `none` | `none`, `groq`, `gemini`, `openai`, `ollama` |
| `AI_API_KEY` | *(empty)* | Groq/OpenAI API key |
| `AI_EXTERNAL_PROCESSING_APPROVED` | `false` | `true` to send data to external AI APIs |
| `AI_EMBEDDING_PROVIDER` | `fastembed` | `fastembed` (local, default), `ollama` |
| `STORAGE_PROVIDER` | `local` | `local` or `s3` |
| `S3_BUCKET` | *(empty)* | Required when `STORAGE_PROVIDER=s3` |
| `S3_ENDPOINT_URL` | *(empty)* | MinIO endpoint, e.g. `http://minio:9000` |
| `S3_ACCESS_KEY_ID` | *(empty)* | S3/MinIO access key |
| `S3_SECRET_ACCESS_KEY` | *(empty)* | S3/MinIO secret key |
| `MALWARE_SCANNER` | `none` | `none` or `clamav` |
| `CLAMAV_HOST` | `clamav` | ClamAV container hostname |
| `EMAIL_PROVIDER` | `none` | `none` or `smtp` |
| `EMAIL_SMTP_HOST` | *(empty)* | SMTP server hostname |
| `EMAIL_SMTP_PORT` | `587` | SMTP port |
| `EMAIL_SMTP_USERNAME` | *(empty)* | SMTP username |
| `EMAIL_SMTP_PASSWORD` | *(empty)* | SMTP password |
| `EMAIL_FROM_ADDRESS` | *(empty)* | Sender address |
| `TTS_PROVIDER` | `none` | `none`, `edge_tts`, `sapi5` |
| `LIVEKIT_URL` | `ws://localhost:7880` | LiveKit server WebSocket URL |
| `LIVEKIT_API_KEY` | `terracase` | LiveKit API key (matches `livekit.yaml`) |
| `LIVEKIT_API_SECRET` | *(must set)* | LiveKit API secret |
| `VOICE_SERVICE_SECRET` | *(must set)* | Service-to-service JWT signing key |
| `VOICE_REAL_MODE` | `false` | `true` to accept real complaint references |
| `WEB_BASE_URL` | `http://localhost:3000` | Used in voice call link notifications |
| `VOICE_OTP_TTL_MINUTES` | `15` | OTP validity window |

### `apps/voice-agent/.env`

| Variable | Description |
|---|---|
| `LIVEKIT_URL` | LiveKit WebSocket URL |
| `LIVEKIT_API_KEY` | Must match the API server |
| `LIVEKIT_API_SECRET` | Must match the API server |
| `GROQ_API_KEY` | Free at [console.groq.com](https://console.groq.com) |
| `TERRACASE_API_URL` | FastAPI base URL the agent calls |
| `VOICE_SERVICE_SECRET` | Must match the API server |
| `KOKORO_BASE_URL` | Kokoro-FastAPI TTS endpoint (optional) |

---

## 8. User roles and default accounts

| Role | Portal path | What they can do |
|---|---|---|
| `admin` | `/admin` | Manage users, view all data, configure system |
| `registry_officer` | `/registry` | Review complaints, register cases, request information |
| `investigator` | `/investigator` | Add notes, record findings, generate briefings |
| `adr_officer` | `/adr` | Manage ADR referrals, schedule sessions, propose agreements |
| `advocate` | `/advocate` | View assigned cases, submit responses |
| `finance_officer` | `/finance` | Record transactions, manage obligations |
| `complainant` | `/complainant` | Submit complaints, upload documents, track status |
| `huduma_staff` | `/huduma` | View reports and complaint summaries |

The bootstrap script creates one admin. Create other role accounts via the admin panel at `/admin/users` or via the API:

```bash
# Register a complainant (public endpoint)
curl -X POST http://localhost:8000/api/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"name": "Jane Complainant", "email": "jane@example.com", "password": "StrongPass1!"}'

# Promote to registry officer (admin only)
curl -X PATCH http://localhost:8000/api/v1/auth/users/{user_id} \
  -H "Authorization: Bearer <admin_token>" \
  -H "Content-Type: application/json" \
  -d '{"role": "registry_officer"}'
```

---

## 9. Running the test suite

```bash
cd apps/api

# SQLite-based tests (fast, ~2 min, no Postgres required)
pytest -q -m "not postgres"

# Postgres integration tests (requires running Postgres on port 5433)
export POSTGRES_TEST_DATABASE_URL=postgresql+asyncpg://terracase:terracase@localhost:5433/terracase_test
export REQUIRE_POSTGRES_TESTS=1
# Create the test database if it doesn't exist
docker exec terracase-postgres-1 createdb -U terracase terracase_test 2>/dev/null || true
alembic -x DATABASE_URL=$POSTGRES_TEST_DATABASE_URL upgrade head  # or set DATABASE_URL env
pytest -q -m postgres

# Frontend
cd ../..
npm test            # 5 unit tests
npm run typecheck:web
npm run lint:web
```

**Current state:** 171 SQLite tests pass, 15 Postgres tests pass, 0 failures.

---

## 10. Going live — production checklist

Work through this list in order. Every item is a gate — do not proceed past a blocked item.

### Security gates (must all be green before exposing to users)

- [ ] **TLS/HTTPS everywhere** — the app must be behind a reverse proxy (Nginx/Caddy) with a valid cert. The API and frontend must only be reachable over HTTPS. Never put HTTP endpoints on the public internet.
- [ ] **Replace every placeholder secret:**
  ```
  JWT_SECRET_KEY            ≥32 random chars (openssl rand -hex 32)
  LIVEKIT_API_SECRET        ≥32 random chars
  VOICE_SERVICE_SECRET      ≥32 random chars
  Postgres password         change from "terracase"
  ```
- [ ] **Set `APP_ENV=production`** — the startup validator rejects placeholder secrets and insecure settings automatically.
- [ ] **Set `AUTH_COOKIE_SECURE=true`** — requires HTTPS.
- [ ] **Set `APP_CORS_ORIGINS=https://your-domain.com`** — only HTTPS origins.
- [ ] **Review Postgres credentials** — create a dedicated DB user with minimal permissions:
  ```sql
  CREATE USER terracase_app WITH PASSWORD 'strong-password';
  GRANT CONNECT ON DATABASE terracase TO terracase_app;
  GRANT USAGE ON SCHEMA public TO terracase_app;
  GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO terracase_app;
  GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO terracase_app;
  ```

### Infrastructure gates

- [ ] **S3-compatible object storage** — set `STORAGE_PROVIDER=s3` and configure MinIO (self-hosted) or AWS S3. Documents must not live on ephemeral container storage in production.
  ```env
  STORAGE_PROVIDER=s3
  S3_BUCKET=terracase-documents
  S3_ENDPOINT_URL=http://minio:9000  # or leave empty for AWS S3
  S3_ACCESS_KEY_ID=your-key
  S3_SECRET_ACCESS_KEY=your-secret
  ```
- [ ] **Email delivery** — set `EMAIL_PROVIDER=smtp` and configure SMTP:
  ```env
  EMAIL_PROVIDER=smtp
  EMAIL_SMTP_HOST=smtp.gmail.com
  EMAIL_SMTP_PORT=587
  EMAIL_SMTP_USERNAME=notifications@your-domain.com
  EMAIL_SMTP_PASSWORD=your-app-password
  EMAIL_FROM_ADDRESS=notifications@your-domain.com
  ```
- [ ] **Malware scanning** — enable ClamAV: `MALWARE_SCANNER=clamav` and start it via `--profile clamav`.
- [ ] **Apply all migrations:**
  ```bash
  alembic upgrade head
  alembic check    # must print "No new upgrade operations detected."
  ```
- [ ] **Seed roles and admin:**
  ```bash
  python -m app.scripts.bootstrap_admin
  python -m app.scripts.seed_institutional_corpus
  ```
  Run the worker until it drains all queued jobs before opening to users.

### AI gates

- [ ] **Set `AI_EXTERNAL_PROCESSING_APPROVED`** — keep `false` until you have reviewed the DPA (Kenya Data Protection Act, 2019) implications of sending complaint data to external APIs. When set to `true`, complaint text may be sent to Groq/Gemini.
  - **Safe default:** `AI_PROVIDER=none`, `AI_EXTERNAL_PROCESSING_APPROVED=false` — triage runs local heuristics only.
  - **For RAG search only:** leave `false` — embeddings use FastEmbed locally, no data leaves the server.
  - **For Groq-grounded assessment:** set `AI_PROVIDER=groq`, `AI_API_KEY=gsk_...`, `AI_EXTERNAL_PROCESSING_APPROVED=true` only after PII redaction is confirmed.
- [ ] **Groq API key** — free tier gives 14,400 LLM requests/day and 7,200 audio-seconds/day. Enough for test production. For high traffic, upgrade to paid ($0.05/1M tokens).

### Voice agent gates

- [ ] **Set `VOICE_REAL_MODE=true`** after testing is complete.
- [ ] **LiveKit external IP** — in `apps/voice-agent/livekit.yaml`, set `use_external_ip: true` for any deployment where callers are not on the same local network. Set `rtc.ip_addresses` to your server's public IP if behind NAT.
- [ ] **WEB_BASE_URL** — set to your public domain: `https://your-domain.com`.
- [ ] **Voice OTP delivery** — requires `EMAIL_PROVIDER=smtp` or Africa's Talking SMS integration for real users to receive their OTP. Without delivery, the OTP is only in-app.

### CI/CD gates

- [ ] **GitHub branch protection on `main`:** require `api` + `web` CI jobs to pass before merge.
- [ ] **Never commit secrets** — `.env` files are gitignored. Use GitHub Actions secrets or a vault for CI.

---

## 11. Infrastructure: going live on a VPS

### Recommended minimum server

| Resource | Development | Test production | Full production |
|---|---|---|---|
| CPU | Any | 2 vCPU | 4 vCPU |
| RAM | Any | 4 GB | 8 GB |
| Disk | Any | 40 GB SSD | 100 GB SSD |
| OS | Windows/Mac/Linux | Ubuntu 24.04 LTS | Ubuntu 24.04 LTS |
| Cost (Hetzner CX22) | — | ~€4/month | ~€8/month |

### DNS and TLS

1. Point your domain's A record at the server's public IP.
2. Install Caddy (simplest) or Nginx + Certbot:

**Caddy (recommended — auto TLS):**
```
# /etc/caddy/Caddyfile
your-domain.com {
    reverse_proxy localhost:3000
}

api.your-domain.com {
    reverse_proxy localhost:8000
}

livekit.your-domain.com {
    reverse_proxy localhost:7880
}
```

Then start: `systemctl enable --now caddy`

**Nginx + Certbot:**
```nginx
server {
    server_name your-domain.com;
    location / { proxy_pass http://localhost:3000; }
}
server {
    server_name api.your-domain.com;
    location / {
        proxy_pass http://localhost:8000;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    }
}
```

Then: `certbot --nginx -d your-domain.com -d api.your-domain.com`

### Deployment steps

```bash
# 1. Clone the repo on the server
git clone https://github.com/your-org/terracase.git /opt/terracase
cd /opt/terracase

# 2. Create the production .env at repo root (never commit this)
cat > .env << 'EOF'
APP_ENV=production
JWT_SECRET_KEY=<openssl rand -hex 32>
LIVEKIT_API_SECRET=<openssl rand -hex 32>
VOICE_SERVICE_SECRET=<openssl rand -hex 32>
GROQ_API_KEY=gsk_your_key
APP_CORS_ORIGINS=https://your-domain.com
AUTH_COOKIE_SECURE=true
STORAGE_PROVIDER=s3
S3_BUCKET=terracase-documents
S3_ACCESS_KEY_ID=...
S3_SECRET_ACCESS_KEY=...
EMAIL_PROVIDER=smtp
EMAIL_SMTP_HOST=smtp.your-provider.com
...
WEB_BASE_URL=https://your-domain.com
VOICE_REAL_MODE=true
EOF

# 3. Build and start
docker compose up --build -d

# 4. Apply migrations
docker compose exec api alembic upgrade head

# 5. Bootstrap admin
docker compose exec api python -m app.scripts.bootstrap_admin

# 6. Seed legal corpus
docker compose exec api python -m app.scripts.seed_institutional_corpus
docker compose exec worker python drain_jobs.py

# 7. Verify health
curl https://api.your-domain.com/api/v1/health
```

### Keeping it running

Docker Compose with `restart: unless-stopped` handles container restarts. For the host-level daemon:

```bash
# Install Docker Compose as a systemd service
docker compose up -d                      # already in restart-unless-stopped mode
# Or use a systemd unit that runs docker compose up on boot
```

### Updating the application

```bash
cd /opt/terracase
git pull
docker compose build api worker web voice-agent
docker compose up -d
docker compose exec api alembic upgrade head
```

Zero-downtime: docker compose stops and replaces containers one at a time with `restart: unless-stopped`.

---

## 12. Monitoring and operations

### Health check

```bash
curl https://api.your-domain.com/api/v1/health
# Returns: {"status": "healthy", "service": "TerraCase API"}
```

### Worker status

The worker logs to stdout. Check via:

```bash
docker compose logs -f worker
```

Background job failures are recorded in the `background_jobs` table with `status = "failed"` and an `error_message`. Retry via the notifications retry endpoint:

```bash
# Retry a failed email notification
curl -X POST http://localhost:8000/api/v1/notifications/{id}/retry \
  -H "Authorization: Bearer <admin_token>"
```

### Useful database queries

```sql
-- Overdue cases
SELECT reference, status, deadline FROM cases
WHERE deadline < now() AND status NOT IN ('resolved', 'closed')
ORDER BY deadline;

-- Failed background jobs (last 24h)
SELECT task_type, error_message, attempts, created_at FROM background_jobs
WHERE status = 'failed' AND created_at > now() - interval '24 hours'
ORDER BY created_at DESC;

-- Pending email notifications
SELECT id, title, delivery_attempts, last_error FROM notifications
WHERE channel = 'email' AND delivery_status != 'delivered'
ORDER BY created_at;

-- Voice calls today
SELECT purpose, reference, status, outcome, created_at FROM voice_call_jobs
WHERE created_at::date = current_date
ORDER BY created_at DESC;
```

### Reports

Admin and registry officers can view aggregate reports at `/reports`. The API endpoint:

```bash
curl http://localhost:8000/api/v1/reports/overview \
  -H "Authorization: Bearer <admin_token>"
```

Returns complaints by status, cases by status, overdue cases, and financial aggregations (net collected, gross payments, refunds).

---

## 13. Troubleshooting

### "password authentication failed for user terracase"
Another service on your machine is using port 5432. TerraCase Compose maps to 5433. Check `netstat -ano | grep 5432` and either stop the conflicting service or change the port in `docker-compose.yml` and `apps/api/.env`.

### "No module named 'tzdata'"
```bash
pip install "tzdata>=2025.2"
```

### Worker hangs on first run
It is downloading the FastEmbed model (~150 MB). Watch `docker compose logs -f worker` — it will show a progress bar. Wait for it to complete.

### "Unsafe production configuration" on startup
The `APP_ENV=production` validator rejected a placeholder secret. Check the startup log for the specific field (`JWT_SECRET_KEY`, `AUTH_COOKIE_SECURE`, `APP_CORS_ORIGINS`, `VOICE_SERVICE_SECRET`). Replace the placeholder value and restart.

### Voice agent can't connect to LiveKit
1. Check `docker compose ps livekit` — it must be `Up`.
2. Check `LIVEKIT_URL` in the voice agent env — must match `LIVEKIT_API_KEY` and `LIVEKIT_API_SECRET` in both the API and agent envs.
3. For external callers (non-localhost): ensure ports 7880 (WebSocket) and 50000–50020/UDP are open in your firewall. Set `use_external_ip: true` in `livekit.yaml`.

### "GROQ_API_KEY not set" in voice agent
Get a free key at [console.groq.com](https://console.groq.com). No credit card required. Set it in `apps/voice-agent/.env` as `GROQ_API_KEY=gsk_...`.

### RAG search returns no results
1. Ensure the institutional corpus was seeded: `python -m app.scripts.seed_institutional_corpus`
2. Ensure the worker processed the jobs: check `SELECT retrieval_status FROM institutional_documents;` in Postgres — both rows should show `indexed`.
3. For case evidence: upload a document, let the worker run, then search. Check `SELECT extraction_status, retrieval_status FROM documents WHERE id = '...';`

### Alembic "head mismatch" or migration errors
```bash
# Check current state
alembic current
alembic heads

# If multiple heads exist, they should be merged. The repo ships with a merge
# migration (0013). If you created new migrations locally, merge them:
alembic merge heads -m "merge"
alembic upgrade head
```

### "Port already in use" on 8000 / 3000
```bash
# Find and kill the process
# Windows:
netstat -ano | findstr :8000
taskkill /F /PID <pid>

# Linux/macOS:
lsof -ti:8000 | xargs kill
```

---

*This runbook covers the full TerraCase stack as of sprint completion (Tracks 1–6). For architectural context see `docs/architecture.md`. For the sprint history see `docs/implementation-plan.md` and `docs/sprint-tracks-5-6.md`.*
